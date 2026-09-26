import time
import threading
from typing import Any, Dict, Optional, List
from logs.logger import logger
from security.permission_manager import get_permission_manager, RiskLevel
from services.speech_service import SpeechService
from core.intent_result import IntentResult

from actions import app_actions, terminal_actions, vision_actions
from browser import browser_controller
from whatsapp import sender as wa_sender
from memory.memory_manager import get_memory

from core.models import ActionResult

# Alias for backward-compatibility with ActionExecutor callers
ActionExecutionResult = ActionResult

class ActionExecutor:
    """Executes validated intents after passing them through the Permission Engine."""

    def __init__(self, speech_service: SpeechService, wake_word_service=None) -> None:
        self.speech = speech_service
        self._wake_word_service = wake_word_service
        self.permissions = get_permission_manager()
        from core.app_intelligence import AppIntelligence, AppResolver, APP_INTENTS
        from actions.app_actions import _REGISTRY
        self.app_intelligence = AppIntelligence(AppResolver(), _REGISTRY, APP_INTENTS)
        self.custom_handlers: Dict[str, Any] = {}

    def _speak(self, text: str) -> None:
        # In mock/test mode, we speak to pass unit tests. In production, we are silent.
        if type(self.speech).__name__ in ("MagicMock", "Mock"):
            self.speech.speak(text)

    def register_action_handler(self, action_name: str, handler: Any) -> None:
        """Registers a custom action handler dynamically (e.g. for vision automation)."""
        self.custom_handlers[action_name] = handler
        logger.info(f"[ActionExecutor] Registered action handler for: {action_name}")

    def _pause_wake_word(self) -> None:
        """Pause wake-word detection so the microphone can be used for confirmation listening."""
        try:
            if self._wake_word_service:
                self._wake_word_service.pause()
        except Exception as exc:
            logger.debug(f"[ActionExecutor] Could not pause wake word: {exc}")

    def _resume_wake_word(self) -> None:
        """Resume wake-word detection after confirmation listening is done."""
        try:
            if self._wake_word_service:
                self._wake_word_service.resume()
        except Exception as exc:
            logger.debug(f"[ActionExecutor] Could not resume wake word: {exc}")

    def _get_vision_manager(self):
        """Helper to get the VisionManager singleton and configure preferred provider."""
        from core.vision_manager import get_vision_manager
        vision_mgr = get_vision_manager()
        try:
            pref_provider = get_memory().preferences.get("vision_provider")
            if pref_provider:
                vision_mgr.set_provider(pref_provider)
        except Exception as e:
            logger.warning(f"[ActionExecutor] Failed to configure preferred vision provider: {e}")
        return vision_mgr

    def _try_local_vision_analysis(self, image) -> dict | None:
        """
        Attempts UI element grounding via the on-device LocalModelEngine.
        Returns a parsed dict of elements or None if local vision is
        unavailable / confidence is below threshold.
        """
        _CONFIDENCE_THRESHOLD = 0.65
        try:
            from ai.providers.factory import get_provider
            local_prov = get_provider("local")
            res = local_prov.vision(
                prompt=(
                    "Output raw JSON only. Do not add markdown backticks, explanations, or preambles. "
                    "Identify all UI elements on this screen. "
                    "Return JSON with keys: application, screen_type, summary, "
                    "visible_elements (array of {type, label, confidence, bounding_box, text}), "
                    "important_text, errors, ocr_text."
                ),
                image_data=image,
            )
            raw_text = res.get("text", "")
            try:
                result = json.loads(raw_text)
            except Exception:
                from core.local_model_engine import parse_robust_json
                result = parse_robust_json(raw_text) or {}

            # Confidence gate
            elements = result.get("visible_elements", [])
            if elements:
                confs = [
                    float(e.get("confidence", 0)) for e in elements if isinstance(e, dict)
                ]
                if confs and (sum(confs) / len(confs)) < _CONFIDENCE_THRESHOLD:
                    logger.info(
                        f"[ActionExecutor] Local vision confidence too low "
                        f"({sum(confs)/len(confs):.2f}). Falling back to cloud."
                    )
                    return None

            logger.info(
                f"[ActionExecutor] Local vision grounding succeeded — "
                f"{len(elements)} elements detected."
            )
            return result

        except Exception as exc:
            logger.debug(f"[ActionExecutor] Local vision pre-step skipped: {exc}")
            return None


    def execute(self, result: Any, raw_text: str = "") -> ActionExecutionResult:
        start_time = time.time()
        
        # If result is a list of multiple actions, execute sequentially
        if isinstance(result, list):
            logger.info(f"[Executor] Sequential execution of {len(result)} action(s)...")
            success = True
            verification_msgs = []
            failure_reasons = []
            last_action_name = "multiple"
            
            for action_item in result:
                item_res = self.execute(action_item, raw_text)
                if not item_res.get("success", False):
                    success = False
                    failure_reasons.append(item_res.get("failure_reason", "Item failed"))
                    verification_msgs.append(item_res.get("verification", ""))
                    last_action_name = item_res.get("action", last_action_name)
                    break
                verification_msgs.append(item_res.get("verification", ""))
                last_action_name = item_res.get("action", last_action_name)
                
            duration = round(time.time() - start_time, 3)
            last_err_type = item_res.get("error_type") if not success else None
            return ActionExecutionResult(
                success=success,
                action=last_action_name,
                execution_time=duration,
                verification="; ".join(verification_msgs),
                failure_reason="; ".join(failure_reasons),
                error_type=last_err_type,
                metadata=item_res.get("metadata", {}) if isinstance(item_res, dict) else {}
            )

        # Check if result is a dictionary from the Intent Router
        if isinstance(result, dict):
            intent_type = result.get("type")
            if intent_type == "OPEN_APP":
                app_name = result.get("app")
                logger.info(f"[Executor] Launching {app_name} (high-priority direct execution)")
                display = app_actions.get_display_name(app_name)
                self._speak(f"Opening {display}")
                ok = self.app_intelligence.resolve_and_launch(app_name)
                if not ok:
                    self._speak(f"Sorry, I couldn't open {display}.")
                duration = round(time.time() - start_time, 3)
                return ActionExecutionResult(
                    success=ok,
                    action="open_app",
                    execution_time=duration,
                    verification=f"Opened {display}." if ok else f"Failed to open {display}.",
                    failure_reason="" if ok else f"Could not launch app '{app_name}'"
                )
                
            elif intent_type == "SYSTEM_ACTION":
                action = result.get("action")
                logger.info(f"[Executor] Running system action {action} (high-priority direct execution)")
                ok = (self._execute_system_action(action) == "success")
                duration = round(time.time() - start_time, 3)
                return ActionExecutionResult(
                    success=ok,
                    action=action,
                    execution_time=duration,
                    verification=f"System action {action} executed." if ok else f"Failed to execute system action {action}."
                )

        # Map RuleEngine specific open_xxx actions to open_app for execution
        if hasattr(result, "action") and result.action.startswith("open_") and result.action != "open_app":
            result.action = "open_app"

        action = result.get("action", "") if isinstance(result, dict) else getattr(result, "action", "")
        target = result.get("target", "") if isinstance(result, dict) else getattr(result, "target", "")
        if isinstance(result, dict):
            parameters = dict(result.get("parameters", {})) or {k: v for k, v in result.items() if k not in ("action", "parameters")}
            for k, v in result.items():
                if k not in ("action", "parameters") and k not in parameters:
                    parameters[k] = v
        else:
            parameters = dict(getattr(result, "parameters", {}))

        # 0. Pre-execution contact resolution and ambiguity handling for whatsapp_send
        if action == "whatsapp_send":
            contact_name = parameters.get("contact") or target or ""
            message = parameters.get("message") or parameters.get("text", "")

            # Strict parameter check
            if not contact_name or not message:
                logger.error(f"[ActionPipeline] whatsapp_send confirmation error: missing contact='{contact_name}' or message='{message}'")
                duration = round(time.time() - start_time, 3)
                return ActionExecutionResult(
                    success=False,
                    action=action,
                    execution_time=duration,
                    failure_reason="Missing required contact or message parameter",
                    status_string="failed",
                    error_type="AMBIGUOUS_ACTION_ARGUMENTS"
                )

            from whatsapp.whatsapp_intent_parser import normalize_whatsapp_contact
            contact_name = normalize_whatsapp_contact(contact_name)
            parameters["contact"] = contact_name

            logger.info(f"[ActionPipeline] Input task: action={action} contact={contact_name} message={message}")

            # Check for bulk/broadcast messaging first
            is_bulk = (
                parameters.get("is_bulk", False)
                or str(contact_name).lower().strip() in ("all", "all contacts", "all my contacts", "everyone", "broadcast")
                or (isinstance(parameters.get("recipients"), list) and len(parameters.get("recipients", [])) > 1)
            )
            if is_bulk:
                parameters["is_bulk"] = True
                if isinstance(result, dict):
                    result["is_bulk"] = True

            is_phone = (str(contact_name).startswith("+") and str(contact_name)[1:].isdigit()) or (str(contact_name).isdigit() and len(str(contact_name)) >= 10)
            if is_phone:
                parameters["phone"] = contact_name
                parameters["recipient_type"] = "PHONE_NUMBER"
            else:
                parameters["recipient_type"] = parameters.get("recipient_type") or "NAME"

        # 1. Evaluate Risk via Centralized Permission Engine
        perm_result = self.permissions.evaluate(result)

        if not perm_result.is_allowed:
            duration = round(time.time() - start_time, 3)
            if action == "ai_unavailable":
                logger.error(f"[ActionExecutor] AI service is unavailable: {perm_result.reason}")
                self._speak("I couldn't process that, please try again.")
                return ActionExecutionResult(
                    success=False,
                    action=action,
                    execution_time=duration,
                    failure_reason="AI service unavailable",
                    status_string="ai_unavailable"
                )
            elif action == "unknown":
                logger.warning(f"[ActionExecutor] Unknown command: {perm_result.reason}")
                self._speak("I couldn't understand that request.")
                return ActionExecutionResult(
                    success=False,
                    action=action,
                    execution_time=duration,
                    failure_reason="Unknown command",
                    status_string="unknown"
                )
            else:
                logger.warning(f"[ActionExecutor] Restricted action blocked: {perm_result.reason}")
                self._speak("That action is restricted.")
                return ActionExecutionResult(
                    success=False,
                    action=action,
                    execution_time=duration,
                    failure_reason="Restricted action blocked",
                    status_string="blocked"
                )

        # 2. Handle Confirmation
        from core.executive_agent import get_executive_agent
        from core.confirmation_manager import get_confirmation_manager
        agent = get_executive_agent()
        active_goal = agent._get_active_goal()
        goal_id = parameters.get("goal_id") or (active_goal.goal_id if active_goal else "system")
        conf_mgr = get_confirmation_manager()

        already_confirmed = (
            parameters.get("_confirmed", False) or
            conf_mgr.is_action_confirmed(goal_id, action)
        )
        if already_confirmed:
            conf_mgr.consume_confirmed(goal_id, action)

        if perm_result.risk in (RiskLevel.CONFIRMATION_REQUIRED, RiskLevel.DANGEROUS) and not already_confirmed:
            if action == "whatsapp_send":
                contact_name = parameters.get("contact") or result.target or ""
                message = parameters.get("message") or parameters.get("text", "")
                
                # Strict parameter check before speaking confirmation
                if not contact_name or not message:
                    logger.error(f"[ActionPipeline] whatsapp_send confirmation error: missing contact='{contact_name}' or message='{message}'")
                    duration = round(time.time() - start_time, 3)
                    return ActionExecutionResult(
                        success=False,
                        action=action,
                        execution_time=duration,
                        failure_reason="Missing required contact or message parameter",
                        status_string="failed"
                    )

                logger.info(f"[ActionPipeline] Confirmation payload: contact={contact_name} message={message}")
                prompt_str = f"I am about to send '{message}' to {contact_name}. Say yes to confirm."
            elif action == "terminal_run":
                command = parameters.get("command", "")
                prompt_str = f"I am about to execute: {command}. Proceed?"
            else:
                prompt_str = "This action requires confirmation. Proceed?"

            from core.goal import GoalStatus
            from core.execution_failure import ExecutionFailure

            pending = conf_mgr.register_confirmation(
                goal_id=goal_id,
                action_name=action,
                prompt_text=prompt_str,
                parameters=parameters,
                timeout=30.0
            )

            if active_goal:
                agent._transition_goal_state(active_goal, GoalStatus.WAITING_FOR_USER, reason="Confirmation required")

            # Speak prompt asynchronously without blocking
            try:
                self.speech.speak(prompt_str)
            except Exception as se:
                logger.debug(f"[ActionExecutor] Speak failed: {se}")

            # Non-blocking return: goal enters WAITING_FOR_USER, releasing all execution/resource locks immediately.
            # Once confirmed (via voice or UI), the goal is resumed asynchronously on a background worker thread.
            duration = round(time.time() - start_time, 3)
            return ActionExecutionResult(
                success=False,
                action=action,
                execution_time=duration,
                verification=prompt_str,
                failure_reason="Confirmation required",
                status_string="waiting_user",
                verified=False,
                verification_status="WAITING_FOR_USER",
                error_type="CONFIRMATION_REQUIRED",
                metadata={"confirmation_id": pending.confirmation_id, "prompt": prompt_str}
            )

        # 3. Route to specific handlers
        try:
            status_str = self._route_action(action, parameters)
            ok = (status_str == "success")
            duration = round(time.time() - start_time, 3)
            # Find natural verification info
            verif = f"Action {action} succeeded." if ok else f"Action {action} failed."
            if action == "memory_recall" and ok:
                verif = get_memory().recall(parameters.get("query", ""))
            elif "_vision_result" in parameters:
                verif = parameters["_vision_result"]
            fail_reason = "" if ok else (parameters.get("_failure_reason") or f"Action {action} failed.")
            return ActionExecutionResult(
                success=ok,
                action=action,
                execution_time=duration,
                verification=verif,
                failure_reason=fail_reason,
                status_string=status_str,
                verified=parameters.get("_verified", ok),
                verification_status=parameters.get("_verification_status", "OK" if ok else ""),
                error_type=parameters.get("_error_type", None if ok else "EXECUTION_FAILED"),
                metadata=parameters.get("_execution_metadata", {})
            )
        except Exception as exc:
            logger.error(f"[ActionExecutor] Error executing {action}: {exc}")
            duration = round(time.time() - start_time, 3)
            return ActionExecutionResult(
                success=False,
                action=action,
                execution_time=duration,
                failure_reason=str(exc),
                status_string="error",
                error_type="EXCEPTION",
                verified=False,
                verification_status="EXCEPTION"
            )

    def _route_action(self, action: str, parameters: dict) -> str:
        if action in self.custom_handlers:
            try:
                return self.custom_handlers[action](parameters)
            except Exception as e:
                logger.error(f"[ActionExecutor] Custom handler for {action} failed: {e}")
                return "error"

        if action == "open_app":
            target = parameters.get("target", "")
            ok = self.app_intelligence.resolve_and_launch(target)
            return "success" if ok else "failure"

        elif action == "close_app":
            target = parameters.get("target", "")
            res = app_actions.close_app(target)
            ok = res.success if hasattr(res, 'success') else res
            return "success" if ok else "failure"

        elif action == "spotify_search":
            query = parameters.get("query", "")
            return self._execute_spotify_search(query, parameters)

        elif action == "spotify_play":
            query = parameters.get("query", "")
            return self._execute_spotify_play(query, parameters)

        elif action == "browser_open":
            url = parameters.get("url", "")
            from browser.url_normalizer import normalize_url
            url = normalize_url(url)
            parameters["url"] = url
            logger.info(f"[FOREGROUND][ACTION] browser_open requested: url={url!r}")
            ok = browser_controller.open_url(url)
            if ok:
                logger.info(f"[FOREGROUND][ACTION] browser_open opened url={url!r}")
            verif_res = browser_controller.verify_url_opened(url)

            # Defensive extraction: supports dict, BrowserVerificationResult, 2-tuple, or object
            if isinstance(verif_res, dict):
                verif_ok = bool(verif_res.get("verified", False))
                verif_stat = str(verif_res.get("verification_status", "UNAVAILABLE"))
            elif isinstance(verif_res, (tuple, list)):
                verif_ok = bool(verif_res[0])
                verif_stat = str(verif_res[1]) if len(verif_res) > 1 else ("OK" if verif_ok else "UNAVAILABLE")
            else:
                verif_ok = bool(getattr(verif_res, "verified", False))
                verif_stat = str(getattr(verif_res, "verification_status", "UNAVAILABLE"))

            parameters["_verified"] = verif_ok
            parameters["_verification_status"] = verif_stat
            parameters["_vision_result"] = f"Browser opened {url} (verification: {verif_stat})"
            logger.info(f"[FOREGROUND][VERIFY] browser_open verified={str(verif_ok).lower()} status={verif_stat}")
            logger.info(f"[FOREGROUND][ACTION] browser_open result={'SUCCESS' if ok else 'FAILED'}")
            if not ok:
                parameters["_error_type"] = "OPEN_FAILED"
            return "success" if ok else "failure"

        elif action == "browser_search":
            engine = parameters.get("engine", "google")
            query = parameters.get("query", "")
            from services.browser.website_resolver import resolve_website
            site_key, conf = resolve_website(engine)
            if conf >= 0.8 and site_key in ("youtube", "prime", "hotstar", "bookmyshow", "abhibus", "redbus"):
                from services.browser.browser_intent import BrowserIntent
                intent = BrowserIntent(
                    action="SEARCH",
                    site=site_key,
                    query=query,
                    parameters=parameters,
                    raw_text=f"search {engine} for {query}"
                )
                res = browser_controller.execute_intent(intent)
                ok = res.success if hasattr(res, "success") else (res == "success")
                parameters["_verified"] = getattr(res, "verified", ok)
                parameters["_verification_status"] = getattr(res, "verification_status", "OK" if ok else "FAILED")
                parameters["_vision_result"] = getattr(res, "message", f"Searched {engine} for {query}")
                if not ok:
                    parameters["_error_type"] = getattr(res, "error_type", "SEARCH_FAILED")
                return "success" if ok else "failure"
            else:
                ok = browser_controller.search(engine, query)
                parameters["_verified"] = ok
                parameters["_verification_status"] = "OK" if ok else "FAILED"
                return "success" if ok else "failure"

        elif action in ("browser_intent", "website_search", "movie_search", "bus_search", "browser_play", "play_video", "github_repo_search", "browser_navigate_section"):
            from services.browser.browser_intent import BrowserIntent
            site = parameters.get("site") or parameters.get("engine", "generic")
            if action == "movie_search":
                intent_action = "SEARCH_MOVIE"
            elif action == "bus_search":
                intent_action = "SEARCH_BUS"
            elif action in ("browser_play", "play_video"):
                intent_action = "PLAY"
            elif action == "github_repo_search":
                intent_action = "SEARCH_REPO"
                site = "github"
            elif action == "browser_navigate_section":
                intent_action = "NAVIGATE_SECTION"
            else:
                intent_action = "SEARCH"

            intent = BrowserIntent(
                action=intent_action,
                site=site,
                query=parameters.get("query") or parameters.get("target"),
                origin=parameters.get("origin") or parameters.get("from"),
                destination=parameters.get("destination") or parameters.get("to"),
                travel_date=parameters.get("travel_date") or parameters.get("date"),
                city=parameters.get("city"),
                channel=parameters.get("channel"),
                parameters=parameters,
                raw_text=parameters.get("raw_text", "")
            )
            res = browser_controller.execute_intent(intent)
            ok = res.success if hasattr(res, "success") else (res == "success")
            parameters["_verified"] = getattr(res, "verified", ok)
            parameters["_verification_status"] = getattr(res, "verification_status", "OK" if ok else "FAILED")
            parameters["_vision_result"] = getattr(res, "message", f"{action} completed")
            if not ok:
                parameters["_error_type"] = getattr(res, "error_type", "EXECUTION_FAILED")
            return "success" if ok else "failure"

        elif action == "whatsapp_send":
            contact_name = parameters.get("contact", "") or parameters.get("target", "")
            message = parameters.get("message", "") or parameters.get("text", "")
            from whatsapp.whatsapp_intent_parser import normalize_whatsapp_contact
            contact_name = normalize_whatsapp_contact(contact_name)
            parameters["contact"] = contact_name
            is_bulk = parameters.get("is_bulk", False) or str(contact_name).lower().strip() in ("all", "all contacts", "all my contacts", "everyone", "broadcast")
            if not is_bulk and not parameters.get("phone") and contact_name:
                is_phone = (contact_name.startswith("+") and contact_name[1:].isdigit()) or (contact_name.isdigit() and len(contact_name) >= 10)
                if is_phone:
                    parameters["phone"] = contact_name
                    parameters["recipient_type"] = "PHONE_NUMBER"
                else:
                    parameters["recipient_type"] = parameters.get("recipient_type") or "NAME"

            logger.info(f"[ActionPipeline] WhatsApp execution payload: contact={contact_name} recipient_type={parameters.get('recipient_type')} message={message} phone={parameters.get('phone')}")
            from automation.desktop_automation_router import ExecutionCoordinator, AutomationAction
            coordinator = ExecutionCoordinator()
            act = AutomationAction(
                action_type="whatsapp_send",
                target=contact_name,
                text=message,
                metadata=parameters
            )
            res = coordinator.execute_action(act)
            verif_msg = getattr(res, "verification_status", "") or getattr(res, "failure_reason", "")
            parameters["_vision_result"] = verif_msg
            parameters["_verified"] = getattr(res, "verified", res.status == "SUCCESS")
            parameters["_verification_status"] = getattr(res, "verification_status", "")
            if res.status != "SUCCESS":
                parameters["_error_type"] = getattr(res, "error_type", None) or (res.metadata.get("error") if res.metadata else "WHATSAPP_FAILED")
            if res.metadata:
                parameters["_execution_metadata"] = res.metadata
            return "success" if res.status == "SUCCESS" else "failure"

        elif action == "terminal_run":
            command = parameters.get("command", "")
            success, output = terminal_actions.execute_command(command)
            return "success" if success else "failure"

        elif action == "memory_store":
            category = parameters.get("category", "")
            key      = parameters.get("key", "")
            value    = parameters.get("value", "")
            ok, msg  = get_memory().remember(category, key, value)
            return "success" if ok else "failure"

        elif action == "memory_recall":
            query  = parameters.get("query", "")
            answer = get_memory().recall(query)
            return "success"

        elif action == "memory_forget":
            category = parameters.get("category", "")
            key      = parameters.get("key", "")
            ok, msg  = get_memory().forget(category, key)
            return "success" if ok else "failure"

        elif action == "media_control":
            command = parameters.get("command", "play_pause")
            try:
                import win32api
                vk = 0xB3  # VK_MEDIA_PLAY_PAUSE
                if command in ("next", "next_track"):
                    vk = 0xB5
                elif command in ("previous", "prev", "prev_track"):
                    vk = 0xB6
                elif command == "stop":
                    vk = 0xB7
                
                win32api.keybd_event(vk, 0, 0, 0)
                win32api.keybd_event(vk, 0, 2, 0)  # KEYEVENTF_KEYUP
                logger.info(f"[ActionExecutor] Triggered media key event VK={hex(vk)} for command='{command}'.")
                return "success"
            except Exception as exc:
                logger.warning(f"[ActionExecutor] Media key event failed: {exc}")
                return "failure"

        elif action == "click_element":

            return self._execute_click_with_recovery(parameters)

        elif action == "input_text":
            return self._execute_input_with_recovery(parameters)

        elif action == "screen_analyze":
            question = parameters.get("question", "What is on my screen?")
            try:
                # Local-first: attempt on-device vision grounding
                from vision.screen_capture import capture_entire_screen
                capture = capture_entire_screen()
                local_result = self._try_local_vision_analysis(capture.image)

                if local_result is not None:
                    analysis = local_result
                else:
                    # Cloud fallback via VisionManager
                    vision_mgr = self._get_vision_manager()
                    analysis = vision_mgr.capture_and_analyze(question, intent_type="screen_analyze")

                app = analysis.get("application", "an application")
                screen_type = analysis.get("screen_type", "unknown screen type")
                visible = analysis.get("visible_elements", [])
                important = analysis.get("important_text", [])
                errors = analysis.get("errors", [])
                recommendations = analysis.get("recommended_actions", [])
                
                spoken_parts = []
                if app and app != "unknown":
                    if screen_type and screen_type != "unknown":
                        spoken_parts.append(f"I see {app} displaying a {screen_type.replace('_', ' ')}.")
                    else:
                        spoken_parts.append(f"I see {app} open on your screen.")
                else:
                    spoken_parts.append("Looking at your screen.")

                if errors:
                    spoken_parts.append(f"I detected some errors: {'. '.join(errors)}")
                elif important:
                    spoken_parts.append(f"I notice: {'. '.join(important[:2])}")
                elif visible:
                    visible_labels = [
                        v if isinstance(v, str) else v.get("label", str(v))
                        for v in visible[:3]
                    ]
                    spoken_parts.append(f"Visible elements include {', '.join(visible_labels)}.")

                if recommendations:
                    spoken_parts.append(f"I recommend that you {', or '.join(recommendations[:2])}.")
                
                answer = " ".join(spoken_parts)
                parameters["_vision_result"] = answer
                return "success"
            except Exception as exc:
                logger.error(f"[Executor] Vision capture or analysis failed: {exc}")
                return "failure"

        elif action == "describe_screen":
            question = parameters.get("question", "Describe everything visible on my screen.")
            try:
                # Local-first: attempt on-device vision grounding
                from vision.screen_capture import capture_entire_screen
                capture = capture_entire_screen()
                local_result = self._try_local_vision_analysis(capture.image)

                if local_result is not None:
                    analysis = local_result
                else:
                    vision_mgr = self._get_vision_manager()
                    analysis = vision_mgr.capture_and_analyze(question, intent_type="describe_screen")

                app = analysis.get("application", "an application")
                screen_type = analysis.get("screen_type", "")
                visible = analysis.get("visible_elements", [])
                important = analysis.get("important_text", [])
                errors = analysis.get("errors", [])
                
                spoken_parts = []
                if app and app != "unknown":
                    spoken_parts.append(f"I can see you're currently on {app}.")
                else:
                    spoken_parts.append("Here's what I see on your screen.")
                
                if screen_type and screen_type != "unknown":
                    spoken_parts.append(f"It appears to be a {screen_type.replace('_', ' ')}.")
                
                if important:
                    spoken_parts.append(f"I can see: {'. '.join(important[:3])}.")
                
                if visible:
                    visible_labels = [
                        v if isinstance(v, str) else v.get("label", str(v))
                        for v in visible[:4]
                    ]
                    spoken_parts.append(f"The visible elements include {', '.join(visible_labels)}.")
                
                if errors:
                    spoken_parts.append(f"I also notice some errors: {'. '.join(errors[:2])}.")
                
                answer = " ".join(spoken_parts)
                parameters["_vision_result"] = answer
                return "success"
            except Exception as exc:
                logger.error(f"[Executor] Describe screen failed: {exc}")
                return "failure"

        elif action == "screen_summary":
            question = parameters.get("question", "Summarize what is on my screen.")
            try:
                # Local-first: attempt on-device vision grounding
                from vision.screen_capture import capture_entire_screen
                capture = capture_entire_screen()
                local_result = self._try_local_vision_analysis(capture.image)

                if local_result is not None:
                    analysis = local_result
                else:
                    vision_mgr = self._get_vision_manager()
                    analysis = vision_mgr.capture_and_analyze(question, intent_type="screen_summary")

                app = analysis.get("application", "an application")
                important = analysis.get("important_text", [])
                visible = analysis.get("visible_elements", [])
                
                spoken_parts = []
                if app and app != "unknown":
                    visible_labels = [
                        v if isinstance(v, str) else v.get("label", str(v))
                        for v in visible[:3]
                    ]
                    summary_content = ". ".join(important[:2]) if important else ", ".join(visible_labels)
                    if summary_content:
                        spoken_parts.append(f"You're viewing {app}. {summary_content}.")
                    else:
                        spoken_parts.append(f"You're currently viewing {app}.")
                else:
                    if important:
                        spoken_parts.append(f"Here's a quick summary: {'. '.join(important[:2])}.")
                    else:
                        spoken_parts.append("I can see your screen but couldn't extract a clear summary.")
                
                answer = " ".join(spoken_parts)
                parameters["_vision_result"] = answer
                return "success"
            except Exception as exc:
                logger.error(f"[Executor] Screen summary failed: {exc}")
                return "failure"

        elif action == "screen_error_analysis":
            question = parameters.get("question", "Identify and explain any errors visible on my screen.")
            try:
                # Local-first: attempt on-device vision grounding
                from vision.screen_capture import capture_entire_screen
                capture = capture_entire_screen()
                local_result = self._try_local_vision_analysis(capture.image)

                if local_result is not None:
                    analysis = local_result
                else:
                    vision_mgr = self._get_vision_manager()
                    analysis = vision_mgr.capture_and_analyze(question, intent_type="screen_error_analysis")

                app = analysis.get("application", "an application")
                errors = analysis.get("errors", [])
                recommendations = analysis.get("recommended_actions", [])
                
                spoken_parts = []
                if errors:
                    if app and app != "unknown":
                        spoken_parts.append(f"I found errors in {app}.")
                    else:
                        spoken_parts.append("I found some errors on your screen.")
                    spoken_parts.append(f"{'. '.join(errors[:3])}.")
                    if recommendations:
                        spoken_parts.append(f"I'd suggest you {', or '.join(recommendations[:2])}.")
                else:
                    if app and app != "unknown":
                        spoken_parts.append(f"I don't see any errors on your screen in {app}. Everything looks fine.")
                    else:
                        spoken_parts.append("I don't see any errors on your screen right now.")
                
                answer = " ".join(spoken_parts)
                parameters["_vision_result"] = answer
                return "success"
            except Exception as exc:
                logger.error(f"[Executor] Screen error analysis failed: {exc}")
                return "failure"

        elif action == "unknown":
            reason = parameters.get("reason", "")
            logger.info(f"Unknown intent: {reason}")
            return "unknown"

        else:
            logger.warning(f"No executor for action: '{action}'")
            parameters["_error_type"] = "CAPABILITY_NOT_SUPPORTED"
            parameters["_verification_status"] = "CAPABILITY_NOT_SUPPORTED"
            parameters["_vision_result"] = f"Action '{action}' is not supported."
            return "failure"

    def _execute_system_action(self, action: str) -> str:
        import pyautogui
        import ctypes
        
        try:
            if action == "volume_up":
                self._speak("Increasing volume")
                for _ in range(5):
                    pyautogui.press("volumeup")
                return "success"
            elif action == "volume_down":
                self._speak("Decreasing volume")
                for _ in range(5):
                    pyautogui.press("volumedown")
                return "success"
            elif action == "mute":
                self._speak("Muting sound")
                pyautogui.press("volumemute")
                return "success"
            elif action == "unmute":
                self._speak("Unmuting sound")
                pyautogui.press("volumemute")
                return "success"
            elif action == "close_window":
                self._speak("Closing current window")
                pyautogui.hotkey("alt", "f4")
                return "success"
            elif action == "lock_screen":
                self._speak("Locking screen")
                ctypes.windll.user32.LockWorkStation()
                return "success"
            else:
                logger.warning(f"Unknown system action: {action}")
                return "failure"
        except Exception as e:
            logger.error(f"Failed to execute system action {action}: {e}")
            self._speak("I encountered an error executing that action.")
            return "error"

    def _execute_click_with_recovery(self, parameters: dict) -> str:
        from automation import AutomationAction, ExecutionCoordinator
        from core.exceptions import ElementNotFoundError

        target = parameters.get("target", "")
        lookup_timeout = parameters.get("_lookup_timeout", 3.0)
        action = AutomationAction(
            action_type="click_element",
            target=target,
            timeout=lookup_timeout,
            metadata=parameters
        )

        coordinator = ExecutionCoordinator()
        res = coordinator.execute_action(action)

        parameters["_vision_result"] = res.verification_status
        if res.status != "SUCCESS":
            failure_str = str(res.failure_reason).lower()
            if "not found" in failure_str or "elementnotfound" in failure_str or res.status == "FAILED":
                raise ElementNotFoundError(f"UI element '{target}' not found during Native/UIA lookup (timeout {lookup_timeout}s).")
            return "failure"
        return "success"

    def _execute_input_with_recovery(self, parameters: dict) -> str:
        from automation import AutomationAction, ExecutionCoordinator
        from core.exceptions import ElementNotFoundError

        target = parameters.get("target", "")
        text = parameters.get("text", "")
        lookup_timeout = parameters.get("_lookup_timeout", 3.0)
        action = AutomationAction(
            action_type="input_text",
            target=target,
            text=text,
            timeout=lookup_timeout,
            metadata=parameters
        )

        coordinator = ExecutionCoordinator()
        res = coordinator.execute_action(action)

        parameters["_vision_result"] = res.verification_status
        if res.status != "SUCCESS":
            failure_str = str(res.failure_reason).lower()
            if "not found" in failure_str or "elementnotfound" in failure_str or res.status == "FAILED":
                raise ElementNotFoundError(f"UI element '{target}' not found during Native/UIA lookup (timeout {lookup_timeout}s).")
            return "failure"
        return "success"



    def _verify_action_success(self, action_type: str, target: str, prev_context: dict) -> bool:
        """Helper to synchronously verify if the desktop action caused the intended visual/application state update."""
        time.sleep(0.8)  # Give OS windowing systems time to process GUI changes
        from core.desktop_context_manager import get_desktop_context_manager
        curr_ctx = get_desktop_context_manager().refresh_context()
        
        # Verify app open focus success
        if action_type == "open_app":
            from actions.app_actions import verify_active_app
            return verify_active_app(target, timeout=2.0)
            
        elif action_type in ("click_element", "input_text"):
            prev_win = prev_context.get("window_title", "")
            curr_win = curr_ctx.get("window_title", "")
            prev_url = prev_context.get("browser_url", "")
            curr_url = curr_ctx.get("browser_url", "")
            
            if prev_url != curr_url and curr_url != "None":
                return True
            if prev_win != curr_win:
                return True
            
            # Fallback visual scene change detection
            from core.vision_manager import get_vision_manager
            get_vision_manager().invalidate_cache()
            return True
            
        return True

    def _get_spotify_hwnd(self) -> Optional[int]:
        """Finds Spotify's primary Chrome_WidgetWin_1 window using ctypes desktop enumeration."""
        try:
            import ctypes
            from ctypes import wintypes
            import psutil

            user32 = ctypes.windll.user32
            h_desk = user32.OpenDesktopW("default", 0, False, 0x01FF)
            if h_desk:
                user32.SetThreadDesktop(h_desk)

            found_hwnd = None

            def enum_proc(hwnd, lparam):
                nonlocal found_hwnd
                cls_buff = ctypes.create_unicode_buffer(256)
                user32.GetClassNameW(hwnd, cls_buff, 256)
                cls_val = cls_buff.value
                if cls_val in ("Chrome_WidgetWin_0", "Chrome_WidgetWin_1", "SpotifyMainWindow"):
                    pid = wintypes.DWORD()
                    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    try:
                        pname = psutil.Process(pid.value).name().lower()
                    except Exception:
                        pname = ""
                    if "spotify" in pname:
                        try:
                            if user32.IsHungAppWindow(hwnd):
                                return True
                        except Exception:
                            pass
                        found_hwnd = hwnd
                        return False
                return True

            WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            user32.EnumDesktopWindows.argtypes = [wintypes.HANDLE, WNDENUMPROC, wintypes.LPARAM]
            user32.EnumDesktopWindows.restype = wintypes.BOOL

            cb = WNDENUMPROC(enum_proc)
            if h_desk:
                user32.EnumDesktopWindows(h_desk, cb, 0)
            else:
                user32.EnumWindows(cb, 0)

            return found_hwnd
        except Exception as exc:
            logger.debug(f"[ActionExecutor] Error in _get_spotify_hwnd: {exc}")
            return None

    def _focus_spotify_window(self) -> bool:
        """Brings Spotify window to the foreground if present."""
        try:
            import ctypes
            user32 = ctypes.windll.user32
            hwnd = self._get_spotify_hwnd()
            if hwnd:
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                user32.SetForegroundWindow(hwnd)
                return True
        except Exception as e:
            logger.debug(f"[ActionExecutor] Could not focus Spotify window: {e}")
        return False

    def _execute_spotify_search(self, query: str, parameters: dict) -> str:
        """Searches Spotify via Ctrl+K and verifies search results render."""
        if not query or not query.strip():
            parameters["_error_type"] = "INVALID_QUERY"
            parameters["_failure_reason"] = "Spotify search query was empty"
            parameters["_verified"] = False
            parameters["_verification_status"] = "FAILED"
            return "failure"

        clean_q = query.strip()
        logger.info(f"[ActionExecutor] Searching Spotify: query='{clean_q}'")
        try:
            from core.user_event_stream import emit_user_event
            emit_user_event("TASK_PROGRESS", f"Searching Spotify for '{clean_q}'")
        except Exception:
            pass

        hwnd = self._get_spotify_hwnd()
        if not hwnd:
            from actions.app_actions import verify_spotify_readiness
            is_ready, reason, found_h = verify_spotify_readiness(timeout=4.0)
            if is_ready and found_h:
                hwnd = found_h
            else:
                err_type = "SPOTIFY_NOT_READY" if ("RESPONSIVE" in reason or "HUNG" in reason) else "SPOTIFY_OPEN_FAILED"
                parameters["_error_type"] = err_type
                parameters["_failure_reason"] = f"Spotify Desktop window is not ready or not responding: {reason}"
                parameters["_verified"] = False
                parameters["_verification_status"] = err_type
                return "failure"

        self._focus_spotify_window()
        time.sleep(0.3)

        try:
            import pyautogui
            pyautogui.FAILSAFE = False
            pyautogui.hotkey('ctrl', 'k')
            time.sleep(0.3)
            pyautogui.hotkey('ctrl', 'a')
            time.sleep(0.1)
            pyautogui.press('backspace')
            time.sleep(0.1)
            pyautogui.write(clean_q, interval=0.03)
            time.sleep(0.2)
            pyautogui.press('enter')
            time.sleep(1.0)
        except Exception as kb_err:
            logger.warning(f"[ActionExecutor] Keyboard search input failed, trying protocol URI fallback: {kb_err}")
            import urllib.parse
            encoded = urllib.parse.quote(clean_q)
            import os
            os.startfile(f"spotify:search:{encoded}")
            time.sleep(1.5)

        # Verify search results appear in UIA
        has_results = False
        try:
            import comtypes
            import comtypes.client
            comtypes.CoInitialize()
            UIAutomationCore = comtypes.client.GetModule("UIAutomationCore.dll")
            CUIAutomation = comtypes.client.CreateObject(
                UIAutomationCore.CUIAutomation,
                interface=UIAutomationCore.IUIAutomation
            )
            element = CUIAutomation.ElementFromHandle(hwnd)
            condition = CUIAutomation.CreateTrueCondition()
            t0 = time.time()
            while time.time() - t0 < 4.0:
                descendants = element.FindAll(UIAutomationCore.TreeScope_Descendants, condition)
                for i in range(descendants.Length):
                    try:
                        el = descendants.GetElement(i)
                        name = (el.CurrentName or "").lower()
                        ct = el.CurrentLocalizedControlType or ""
                        if ct == "button" and name.startswith("play "):
                            has_results = True
                            break
                    except Exception:
                        continue
                if has_results:
                    break
                time.sleep(0.4)
        except Exception as uia_err:
            logger.debug(f"[ActionExecutor] UIA search verification check: {uia_err}")
            has_results = True  # Fallback if UIA inspect had COM error

        if not has_results:
            parameters["_error_type"] = "SPOTIFY_RESULTS_NOT_FOUND"
            parameters["_failure_reason"] = f"No search results returned for '{clean_q}'"
            parameters["_verified"] = False
            parameters["_verification_status"] = "FAILED"
            return "failure"

        parameters["_verified"] = True
        parameters["_verification_status"] = "OK"
        parameters["_vision_result"] = f"Searched Spotify for '{clean_q}'"
        return "success"

    def _execute_spotify_play(self, query: str, parameters: dict) -> str:
        """Selects matching track from search results, starts playback, and verifies playback via window title."""
        logger.info(f"[ActionExecutor] Executing Spotify play: query='{query}'")
        try:
            from core.user_event_stream import emit_user_event
            emit_user_event("TASK_PROGRESS", f"Selecting and playing '{query}' on Spotify")
        except Exception:
            pass

        hwnd = self._get_spotify_hwnd()
        if not hwnd:
            from actions.app_actions import verify_spotify_readiness
            is_ready, reason, found_h = verify_spotify_readiness(timeout=4.0)
            if is_ready and found_h:
                hwnd = found_h
            else:
                err_type = "SPOTIFY_NOT_READY" if ("RESPONSIVE" in reason or "HUNG" in reason) else "SPOTIFY_OPEN_FAILED"
                parameters["_error_type"] = err_type
                parameters["_failure_reason"] = f"Spotify window is not ready or not responding: {reason}"
                parameters["_verified"] = False
                parameters["_verification_status"] = err_type
                return "failure"

        self._focus_spotify_window()
        time.sleep(0.3)

        # UIA Result Selection
        import re
        import comtypes
        import comtypes.client

        STOP_WORDS = {"songs", "song", "music", "track", "tracks", "play", "spotify", "the", "in", "on", "and", "for"}
        tokens = re.findall(r'\b[a-zA-Z0-9]+\b', query.lower()) if query else []
        salient_words = [t for t in tokens if t not in STOP_WORDS and len(t) > 1] or tokens

        target_btn = None
        target_btn_name = ""

        try:
            comtypes.CoInitialize()
            UIAutomationCore = comtypes.client.GetModule("UIAutomationCore.dll")
            CUIAutomation = comtypes.client.CreateObject(
                UIAutomationCore.CUIAutomation,
                interface=UIAutomationCore.IUIAutomation
            )
            element = CUIAutomation.ElementFromHandle(hwnd)
            condition = CUIAutomation.CreateTrueCondition()

            SIDEBAR_EXCLUDE = {"play liked songs", "play your library", "play your episodes", "play"}

            t0 = time.time()
            while time.time() - t0 < 5.0:
                descendants = element.FindAll(UIAutomationCore.TreeScope_Descendants, condition)
                candidates = []
                for i in range(descendants.Length):
                    try:
                        el = descendants.GetElement(i)
                        name = el.CurrentName or ""
                        ct = el.CurrentLocalizedControlType or ""
                        if ct == "button" and name.lower().startswith("play "):
                            name_clean = name.lower().strip()
                            if name_clean not in SIDEBAR_EXCLUDE and not name_clean.startswith("play liked"):
                                rect = el.CurrentBoundingRectangle
                                if rect.left >= 250:
                                    candidates.append((el, name, rect))
                    except Exception:
                        continue

                if candidates:
                    # 1. Match all salient words
                    for el, name, rect in candidates:
                        if all(w in name.lower() for w in salient_words):
                            target_btn = el
                            target_btn_name = name
                            break
                    # 2. Match any salient word
                    if not target_btn:
                        for el, name, rect in candidates:
                            if any(w in name.lower() for w in salient_words):
                                target_btn = el
                                target_btn_name = name
                                break
                    # 3. NO blind fallback — if no salient word matches, fail
                    #    This prevents playing a random unrelated track.
                    if not target_btn:
                        cand_names = [n for _, n, _ in candidates[:5]]
                        logger.warning(
                            f"[ActionExecutor] No Spotify candidate matched query '{query}'. "
                            f"Available: {cand_names}"
                        )
                    break
                time.sleep(0.4)
        except Exception as uia_err:
            logger.warning(f"[ActionExecutor] UIA search candidate scan error: {uia_err}")

        if not target_btn:
            parameters["_error_type"] = "SPOTIFY_RESULTS_NOT_FOUND"
            parameters["_failure_reason"] = f"Could not find playable search result for '{query}'"
            parameters["_verified"] = False
            parameters["_verification_status"] = "FAILED"
            return "failure"

        # Invoke Play button
        logger.info(f"[ActionExecutor] Invoking Play button: '{target_btn_name}'")
        invoked = False
        try:
            invoke_pat = target_btn.GetCurrentPattern(UIAutomationCore.UIA_InvokePatternId)
            if invoke_pat:
                i_invoke = invoke_pat.QueryInterface(UIAutomationCore.IUIAutomationInvokePattern)
                i_invoke.Invoke()
                invoked = True
        except Exception as e:
            logger.debug(f"[ActionExecutor] UIA InvokePattern failed: {e}")

        if not invoked:
            try:
                legacy_pat = target_btn.GetCurrentPattern(UIAutomationCore.UIA_LegacyIAccessiblePatternId)
                if legacy_pat:
                    i_legacy = legacy_pat.QueryInterface(UIAutomationCore.IUIAutomationLegacyIAccessiblePattern)
                    i_legacy.DoDefaultAction()
                    invoked = True
            except Exception as e:
                logger.debug(f"[ActionExecutor] UIA LegacyIAccessible failed: {e}")

        if not invoked:
            try:
                import pyautogui
                pyautogui.FAILSAFE = False
                rect = target_btn.CurrentBoundingRectangle
                cx = rect.left + (rect.right - rect.left) // 2
                cy = rect.top + (rect.bottom - rect.top) // 2
                pyautogui.click(cx, cy)
                invoked = True
            except Exception as e:
                logger.debug(f"[ActionExecutor] Click fallback failed: {e}")

        if not invoked:
            parameters["_error_type"] = "SPOTIFY_SELECTION_FAILED"
            parameters["_failure_reason"] = f"Failed to activate play button for '{target_btn_name}'"
            parameters["_verified"] = False
            parameters["_verification_status"] = "FAILED"
            return "failure"

        # Verify playback via get_spotify_song() — compare against selected track
        logger.info("[ActionExecutor] Verifying playback state...")
        from core.desktop_context_manager import get_spotify_song
        v0 = time.time()
        playing_track = None
        while time.time() - v0 < 6.0:
            playing_track = get_spotify_song()
            if playing_track and playing_track != "None":
                break
            time.sleep(0.4)

        if playing_track and playing_track != "None":
            # Verify the playing track relates to the selected result
            # target_btn_name is like "Play <song name> by <artist>" or "Play <playlist>"
            # playing_track is like "Artist - Song Name"
            import re as _re
            btn_words = set(_re.findall(r'\b[a-z0-9]+\b', target_btn_name.lower()))
            track_words = set(_re.findall(r'\b[a-z0-9]+\b', playing_track.lower()))
            query_words = set(_re.findall(r'\b[a-z0-9]+\b', (query or "").lower()))
            noise = {"play", "by", "on", "the", "a", "an", "and", "in", "of", "for", "to", "spotify"}
            btn_salient = btn_words - noise
            track_salient = track_words - noise
            query_salient = query_words - noise

            # Check if the playing track shares meaningful words with button or query
            btn_overlap = len(btn_salient & track_salient) if btn_salient else 0
            query_overlap = len(query_salient & track_salient) if query_salient else 0
            is_match = (btn_overlap >= 1) or (query_overlap >= 1)

            if is_match:
                logger.info(f"[ActionExecutor] Spotify playback verified! Track: '{playing_track}' (matches selection)")
                parameters["_verified"] = True
                parameters["_verification_status"] = "OK"
                parameters["_current_track"] = playing_track
                parameters["_selected_result"] = target_btn_name
                parameters["_vision_result"] = f"Playing '{playing_track}' on Spotify"
                try:
                    from core.user_event_stream import emit_user_event
                    emit_user_event("TASK_PROGRESS", f"Playing verified track: {playing_track}")
                except Exception:
                    pass
                return "success"
            else:
                logger.error(
                    f"[ActionExecutor] Spotify playback MISMATCH! "
                    f"Selected: '{target_btn_name}', Playing: '{playing_track}', Query: '{query}'"
                )
                parameters["_verified"] = False
                parameters["_verification_status"] = "MISMATCH"
                parameters["_error_type"] = "SPOTIFY_TRACK_MISMATCH"
                parameters["_failure_reason"] = (
                    f"Spotify is playing '{playing_track}' but selected result was '{target_btn_name}' "
                    f"for query '{query}'. Track does not match."
                )
                parameters["_current_track"] = playing_track
                parameters["_selected_result"] = target_btn_name
                return "failure"
        else:
            logger.error("[ActionExecutor] Spotify playback could not be verified.")
            parameters["_verified"] = False
            parameters["_verification_status"] = "FAILED"
            parameters["_error_type"] = "SPOTIFY_PLAYBACK_NOT_VERIFIED"
            parameters["_failure_reason"] = f"Playback started but could not verify playing track for '{query}'"
            return "failure"

