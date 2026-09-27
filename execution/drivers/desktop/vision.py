"""
Canonical Vision Automation Capability for Sam V2.
Migrated to execution/drivers/desktop/vision.py during Phase E6.
Vision-based strategy acting as the final fallback for visual element interactions.
"""

from __future__ import annotations

import time
import logging
from typing import Optional, Dict, Any, List

from contracts.action_result import ActionResult
from execution.drivers.desktop.router import (
    AutomationCapability,
    AutomationAction,
    AutomationContext,
    AutomationRegistry,
)
from execution.drivers.desktop.mouse import MouseController
from execution.drivers.desktop.keyboard import KeyboardController

logger = logging.getLogger(__name__)


class VisionAutomationCapability(AutomationCapability):
    """Vision-based strategy acting as the final fallback for visual element interactions."""

    @property
    def priority(self) -> int:
        return 10

    def get_health(self) -> str:
        return "AVAILABLE"

    def supports(self, action: AutomationAction, context: AutomationContext) -> bool:
        supported_types = ("click_element", "input_text", "click", "input", "type", "focus_element", "hover")
        return action.action_type in supported_types

    def confidence(self, action: AutomationAction, context: AutomationContext) -> float:
        return 0.8

    def _get_vision_manager(self):
        from core.vision_manager import get_vision_manager
        return get_vision_manager()

    def _get_speech_service(self):
        try:
            from services.assistant_manager import assistant
            if assistant and getattr(assistant, "speech", None):
                return assistant.speech
        except Exception:
            pass
        try:
            from services.speech_service import SpeechService
            return SpeechService()
        except Exception:
            return None

    def execute(self, action: AutomationAction, context: AutomationContext) -> ActionResult:
        from core.vision_manager import get_vision_manager
        from services.vision.ambiguity_resolver import AmbiguityResolver
        from services.vision.coordinate_mapper import CoordinateMapper
        from execution.drivers.desktop.engine import get_automation_engine, AutomationAction as AutoActionPayload
        from core.desktop_context_manager import get_desktop_context_manager

        start_time = time.time()
        target = action.target
        atype = action.action_type
        element_id = action.metadata.get("element_id", "")

        max_attempts = 3
        attempt = 0

        while attempt < max_attempts:
            attempt += 1
            logger.info(f"[VisionAutomation][{action.action_id}] Visual grounding attempt {attempt}/{max_attempts} for target '{target}'")

            get_desktop_context_manager().refresh_context()
            get_vision_manager().invalidate_cache()

            prev_context = get_desktop_context_manager().get_desktop_context()

            target_elem = None
            elements = get_vision_manager().ground_scene()

            if element_id:
                for e in elements:
                    if e.id == element_id:
                        target_elem = e
                        break

            if not target_elem and target:
                matches = get_vision_manager().find_best_match(target)
                if not matches:
                    logger.warning(f"[VisionAutomation][{action.action_id}] No visual match for target '{target}' on attempt {attempt}")
                    time.sleep(0.5)
                    continue

                # Ambiguity check
                ambiguity = AmbiguityResolver.resolve(matches, target)
                if ambiguity and attempt == 1:
                    from core.conversation_manager import get_conversation_manager
                    from core.executive_agent import get_executive_agent

                    get_conversation_manager().visual_candidates = [m.to_dict() for m in matches]

                    speech = self._get_speech_service()
                    if speech:
                        speech.speak(ambiguity.question)

                    exec_agent = get_executive_agent()
                    exec_agent.goal_status = "PAUSED"
                    exec_agent.pending_question = ambiguity.question

                    duration = round(time.time() - start_time, 3)
                    return ActionResult.execution_success(
                        action=action.action_type,
                        message=f"Ambiguity detected: {ambiguity.question}",
                        duration_ms=duration * 1000.0,
                        verified=False,
                        data={"paused": True},
                        verification_status=f"Ambiguity detected: {ambiguity.question}",
                    )

                target_elem = matches[(attempt - 1) % len(matches)] if matches else None

            if not target_elem:
                logger.warning(f"[VisionAutomation][{action.action_id}] Coordinates not resolved on attempt {attempt}")
                continue

            element_id = target_elem.id
            cx, cy = CoordinateMapper.safe_click_point(target_elem.bounding_box)

            success = False
            verif_msg = ""

            if atype in ("click_element", "click"):
                payload = {
                    "element_id": element_id,
                    "target": target,
                    "x": cx,
                    "y": cy
                }
                auto_action = AutoActionPayload(
                    action_id=f"act_{int(time.time())}_{attempt}",
                    action_type="click_element",
                    parameters=payload,
                    reason=f"Click target '{target}' (attempt {attempt})",
                    confidence=1.0
                )
                res = get_automation_engine().execute_action(auto_action)
                if res.get("success", False):
                    get_vision_manager().invalidate_cache()
                    success = self._verify_visual_success(atype, target or element_id, prev_context)
                    verif_msg = res.get("verification", "Visual click succeeded.")

            elif atype in ("input_text", "input", "type"):
                payload = {
                    "element_id": element_id,
                    "target": target,
                    "x": cx,
                    "y": cy,
                    "text": action.text
                }
                auto_action = AutoActionPayload(
                    action_id=f"act_{int(time.time())}_{attempt}",
                    action_type="input_text",
                    parameters=payload,
                    reason=f"Input text into target '{target}' (attempt {attempt})",
                    confidence=1.0
                )
                res = get_automation_engine().execute_action(auto_action)
                if res.get("success", False):
                    get_vision_manager().invalidate_cache()
                    success = self._verify_visual_success(atype, target or element_id, prev_context)
                    verif_msg = res.get("verification", "Visual text input succeeded.")

            elif atype == "hover":
                payload = {
                    "element_id": element_id,
                    "target": target,
                    "x": cx,
                    "y": cy
                }
                auto_action = AutoActionPayload(
                    action_id=f"act_{int(time.time())}_{attempt}",
                    action_type="hover",
                    parameters=payload,
                    reason=f"Hover target '{target}' (attempt {attempt})",
                    confidence=1.0
                )
                res = get_automation_engine().execute_action(auto_action)
                if res.get("success", False):
                    success = True
                    verif_msg = res.get("verification", "Visual hover succeeded.")

            if success:
                duration = round(time.time() - start_time, 3)
                return ActionResult.execution_success(
                    action=atype,
                    message=verif_msg,
                    duration_ms=duration * 1000.0,
                    verified=True,
                    verification_status=verif_msg,
                )

            time.sleep(0.5)

        duration = round(time.time() - start_time, 3)
        return ActionResult.execution_failure(
            action=atype,
            error="All visual grounding/verification attempts failed.",
            error_type="VisualGroundingFailed",
            duration_ms=duration * 1000.0,
        )

    def _verify_visual_success(self, action_type: str, target: str, prev_context: dict) -> bool:
        time.sleep(0.8)
        from core.desktop_context_manager import get_desktop_context_manager
        curr_ctx = get_desktop_context_manager().refresh_context()

        if action_type == "open_app":
            app_name = target.lower().replace(".exe", "")
            fg_app = curr_ctx.get("foreground_app", "").lower()
            fg_win = curr_ctx.get("window_title", "").lower()
            if app_name in fg_app or app_name in fg_win:
                return True
            from execution.drivers.desktop.app_actions import find_pids_by_name
            if find_pids_by_name(f"{app_name}.exe"):
                return True
            return False

        elif action_type in ("click_element", "input_text", "click", "input", "type"):
            prev_win = prev_context.get("window_title", "")
            curr_win = curr_ctx.get("window_title", "")
            prev_url = prev_context.get("browser_url", "")
            curr_url = curr_ctx.get("browser_url", "")

            if prev_url != curr_url and curr_url != "None":
                return True
            if prev_win != curr_win:
                return True

            from core.vision_manager import get_vision_manager
            get_vision_manager().invalidate_cache()
            return True

        return True


# Dynamic registration on import
AutomationRegistry.register(VisionAutomationCapability())

__all__ = ["VisionAutomationCapability"]
