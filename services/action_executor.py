import time
from logs.logger import logger
from security.permission_manager import get_permission_manager, RiskLevel
from services.speech_service import SpeechService
from typing import Any
from core.intent_result import IntentResult



from actions import app_actions, terminal_actions, vision_actions
from browser import browser_controller
from whatsapp import sender as wa_sender
from memory.memory_manager import get_memory

class ActionExecutor:
    """Executes validated intents after passing them through the Permission Engine."""

    def __init__(self, speech_service: SpeechService) -> None:
        self.speech = speech_service
        self.permissions = get_permission_manager()
        from core.app_intelligence import AppIntelligence, AppResolver, APP_INTENTS
        from actions.app_actions import _REGISTRY
        self.app_intelligence = AppIntelligence(AppResolver(), _REGISTRY, APP_INTENTS)

    def execute(self, result: Any, raw_text: str = "") -> str:
        # If result is a list of multiple actions, execute sequentially
        if isinstance(result, list):
            logger.info(f"[Executor] Sequential execution of {len(result)} action(s)...")
            final_status = "success"
            for action_item in result:
                status = self.execute(action_item, raw_text)
                # Propagate non-success status
                if status != "success" and final_status == "success":
                    final_status = status
            return final_status

        # Check if result is a dictionary from the Intent Router
        if isinstance(result, dict):
            intent_type = result.get("type")
            if intent_type == "OPEN_APP":
                app_name = result.get("app")
                logger.info(f"[Executor] Launching {app_name} (high-priority direct execution)")
                display = app_actions.get_display_name(app_name)
                self.speech.speak(f"Opening {display}")
                ok = self.app_intelligence.resolve_and_launch(app_name)
                if not ok:
                    self.speech.speak(f"Sorry, I couldn't open {display}.")
                return "success" if ok else "failure"
                
            elif intent_type == "SYSTEM_ACTION":
                action = result.get("action")
                logger.info(f"[Executor] Running system action {action} (high-priority direct execution)")
                return self._execute_system_action(action)

        # Map RuleEngine specific open_xxx actions to open_app for execution
        if hasattr(result, "action") and result.action.startswith("open_") and result.action != "open_app":
            result.action = "open_app"

        # 1. Evaluate Risk
        perm_result = self.permissions.evaluate(result)
        
        if not perm_result.is_allowed:
            if result.action == "ai_unavailable":
                logger.error(f"[ActionExecutor] AI service is unavailable: {perm_result.reason}")
                self.speech.speak("I couldn't process that, please try again.")
                return "ai_unavailable"
            elif result.action == "unknown":
                logger.warning(f"[ActionExecutor] Unknown command: {perm_result.reason}")
                self.speech.speak("I couldn't understand that request.")
                return "unknown"
            else:
                logger.warning(f"[ActionExecutor] Restricted action blocked: {perm_result.reason}")
                self.speech.speak("That action is restricted.")
                return "blocked"

        action = result.action
        parameters = result.parameters

        # 2. Handle Confirmation
        if perm_result.risk == RiskLevel.CONFIRMATION_REQUIRED:
            if action == "whatsapp_send":
                contact_name = parameters.get("contact", "")
                message = parameters.get("message", "")
                self.speech.speak(f"I am about to send: {message} to {contact_name}. Say yes to confirm.")
            elif action == "terminal_run":
                command = parameters.get("command", "")
                self.speech.speak(f"I am about to execute: {command}. Proceed?")
            else:
                self.speech.speak("This action requires confirmation. Proceed?")

            answer = self.speech.listen_quick()
            if "yes" not in answer.lower():
                logger.info(f"[ActionExecutor] User cancelled execution (heard: {answer!r}).")
                self.speech.speak("Action cancelled.")
                return "cancelled"

        # 3. Route to specific handlers
        try:
            return self._route_action(action, parameters)
        except Exception as exc:
            logger.error(f"[ActionExecutor] Error executing {action}: {exc}")
            self.speech.speak("I encountered an error executing that command.")
            return "error"

    def _route_action(self, action: str, parameters: dict) -> str:
        if action == "open_app":
            target = parameters.get("target", "")
            display = app_actions.get_display_name(target)
            self.speech.speak(f"Opening {display}")
            ok = self.app_intelligence.resolve_and_launch(target)
            if not ok:
                self.speech.speak(f"Sorry, I couldn't open {display}.")
            return "success" if ok else "failure"

        elif action == "close_app":
            target = parameters.get("target", "")
            display = app_actions.get_display_name(target)
            self.speech.speak(f"Closing {display}")
            res = app_actions.close_app(target)
            ok = res.success if hasattr(res, 'success') else res
            if not ok:
                self.speech.speak(f"Sorry, I couldn't close {display}.")
            return "success" if ok else "failure"

        elif action == "browser_open":
            url = parameters.get("url", "")
            self.speech.speak(f"Opening {url}")
            ok = browser_controller.open_url(url)
            if not ok:
                self.speech.speak(f"Sorry, I couldn't open {url}.")
            return "success" if ok else "failure"

        elif action == "browser_search":
            engine = parameters.get("engine", "google")
            query = parameters.get("query", "")
            self.speech.speak(f"Searching {engine} for {query}")
            ok = browser_controller.search(engine, query)
            if not ok:
                self.speech.speak(f"Sorry, I couldn't search {engine} for that.")
            return "success" if ok else "failure"

        elif action == "whatsapp_send":
            contact_name = parameters.get("contact", "")
            message = parameters.get("message", "")
            ok, status_msg = wa_sender.send_message(contact_name, message)
            self.speech.speak(status_msg)
            return "success" if ok else "failure"

        elif action == "terminal_run":
            command = parameters.get("command", "")
            self.speech.speak(f"Executing {command}...")
            success, output = terminal_actions.execute_command(command)
            
            # Truncate output
            max_speak_len = 100
            clean_output = output.replace("\n", " ")
            if len(clean_output) > max_speak_len:
                spoken_output = clean_output[:max_speak_len] + "... (output truncated)"
            else:
                spoken_output = clean_output
                
            status_word = "succeeded" if success else "failed"
            self.speech.speak(f"Command {status_word}. {spoken_output}")
            return "success" if success else "failure"

        elif action == "memory_store":
            category = parameters.get("category", "")
            key      = parameters.get("key", "")
            value    = parameters.get("value", "")
            ok, msg  = get_memory().remember(category, key, value)
            self.speech.speak(msg)
            return "success" if ok else "failure"

        elif action == "memory_recall":
            query  = parameters.get("query", "")
            answer = get_memory().recall(query)
            self.speech.speak(answer)
            return "success"

        elif action == "memory_forget":
            category = parameters.get("category", "")
            key      = parameters.get("key", "")
            ok, msg  = get_memory().forget(category, key)
            self.speech.speak(msg)
            return "success" if ok else "failure"

        elif action == "screen_analyze":
            question = parameters.get("question", "What is on my screen?")
            self.speech.speak("Taking a look at your screen...")
            
            try:
                from services.vision_manager import VisionManager
                vision_mgr = VisionManager()
                
                # Check user settings/preferences for active vision provider
                try:
                    pref_provider = get_memory().preferences.get("vision_provider")
                    if pref_provider:
                        vision_mgr.set_provider(pref_provider)
                except Exception:
                    pass
                
                # Run structured screen analysis
                analysis = vision_mgr.capture_and_analyze(question, intent_type="screen_analyze")
                
                # Synthesize a natural spoken response from structured fields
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
                    spoken_parts.append(f"Visible elements include {', '.join(visible[:3])}.")

                if recommendations:
                    spoken_parts.append(f"I recommend that you {', or '.join(recommendations[:2])}.")
                
                answer = " ".join(spoken_parts)
                self.speech.speak(answer)
                return "success"
                
            except Exception as exc:
                logger.error(f"[Executor] Vision capture or analysis failed: {exc}")
                self.speech.speak("Sorry, I had trouble analyzing the screen.")
                return "failure"

        elif action == "describe_screen":
            question = parameters.get("question", "Describe everything visible on my screen.")
            self.speech.speak("Let me take a look at your screen...")
            
            try:
                from services.vision_manager import VisionManager
                vision_mgr = VisionManager()
                
                try:
                    pref_provider = get_memory().preferences.get("vision_provider")
                    if pref_provider:
                        vision_mgr.set_provider(pref_provider)
                except Exception:
                    pass
                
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
                    spoken_parts.append(f"The visible elements include {', '.join(visible[:4])}.")
                
                if errors:
                    spoken_parts.append(f"I also notice some errors: {'. '.join(errors[:2])}.")
                
                answer = " ".join(spoken_parts)
                self.speech.speak(answer)
                return "success"
                
            except Exception as exc:
                logger.error(f"[Executor] Describe screen failed: {exc}")
                self.speech.speak("Sorry, I had trouble describing your screen.")
                return "failure"

        elif action == "screen_summary":
            question = parameters.get("question", "Summarize what is on my screen.")
            self.speech.speak("Let me quickly summarize what I see...")
            
            try:
                from services.vision_manager import VisionManager
                vision_mgr = VisionManager()
                
                try:
                    pref_provider = get_memory().preferences.get("vision_provider")
                    if pref_provider:
                        vision_mgr.set_provider(pref_provider)
                except Exception:
                    pass
                
                analysis = vision_mgr.capture_and_analyze(question, intent_type="screen_summary")
                
                app = analysis.get("application", "an application")
                important = analysis.get("important_text", [])
                visible = analysis.get("visible_elements", [])
                
                spoken_parts = []
                if app and app != "unknown":
                    summary_content = ". ".join(important[:2]) if important else ", ".join(visible[:3])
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
                self.speech.speak(answer)
                return "success"
                
            except Exception as exc:
                logger.error(f"[Executor] Screen summary failed: {exc}")
                self.speech.speak("Sorry, I had trouble summarizing your screen.")
                return "failure"

        elif action == "screen_error_analysis":
            question = parameters.get("question", "Identify and explain any errors visible on my screen.")
            self.speech.speak("Let me check for any errors on your screen...")
            
            try:
                from services.vision_manager import VisionManager
                vision_mgr = VisionManager()
                
                try:
                    pref_provider = get_memory().preferences.get("vision_provider")
                    if pref_provider:
                        vision_mgr.set_provider(pref_provider)
                except Exception:
                    pass
                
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
                self.speech.speak(answer)
                return "success"
                
            except Exception as exc:
                logger.error(f"[Executor] Screen error analysis failed: {exc}")
                self.speech.speak("Sorry, I had trouble analyzing errors on your screen.")
                return "failure"

        elif action == "unknown":
            reason = parameters.get("reason", "")
            logger.info(f"Unknown intent: {reason}")
            self.speech.speak("Sorry, I didn't understand that command.")
            return "unknown"

        else:
            logger.warning(f"No executor for action: '{action}'")
            self.speech.speak("I don't know how to do that yet.")
            return "unhandled"

    def _execute_system_action(self, action: str) -> str:
        import pyautogui
        import ctypes
        
        try:
            if action == "volume_up":
                self.speech.speak("Increasing volume")
                for _ in range(5):
                    pyautogui.press("volumeup")
                return "success"
            elif action == "volume_down":
                self.speech.speak("Decreasing volume")
                for _ in range(5):
                    pyautogui.press("volumedown")
                return "success"
            elif action == "mute":
                self.speech.speak("Muting sound")
                pyautogui.press("volumemute")
                return "success"
            elif action == "unmute":
                self.speech.speak("Unmuting sound")
                pyautogui.press("volumemute")
                return "success"
            elif action == "close_window":
                self.speech.speak("Closing current window")
                pyautogui.hotkey("alt", "f4")
                return "success"
            elif action == "lock_screen":
                self.speech.speak("Locking screen")
                ctypes.windll.user32.LockWorkStation()
                return "success"
            else:
                logger.warning(f"Unknown system action: {action}")
                return "failure"
        except Exception as e:
            logger.error(f"Failed to execute system action {action}: {e}")
            self.speech.speak("I encountered an error executing that action.")
            return "error"


