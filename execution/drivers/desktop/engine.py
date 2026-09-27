"""
Canonical Automation Engine module for Sam V2.
Migrated to execution/drivers/desktop/engine.py during Phase E6.
The single execution interface allowed to interact with Windows desktop primitives.
"""

import os
import yaml
import time
import threading
from typing import Dict, Any, Optional, Tuple, List
import logging

from contracts.action_result import ActionResult
from execution.drivers.desktop.mouse import MouseController
from execution.drivers.desktop.keyboard import KeyboardController
from execution.drivers.desktop.window import WindowController
from execution.drivers.desktop.safety import SafetyGuard
from execution.drivers.desktop.validator import ActionValidator
from execution.drivers.desktop.rollback import RollbackManager
from execution.drivers.desktop.queue import AutomationQueue

logger = logging.getLogger(__name__)


class AutomationAction:
    """Action payload representing a desktop automation command."""
    def __init__(
        self,
        action_id: str,
        action_type: str,
        parameters: Dict[str, Any],
        reason: str = "",
        confidence: float = 1.0,
        requires_confirmation: bool = False,
        expected_result: str = ""
    ):
        self.id = action_id
        self.type = action_type
        self.parameters = parameters
        self.reason = reason
        self.confidence = confidence
        self.requires_confirmation = requires_confirmation
        self.expected_result = expected_result
        self.rollback_logged = False


class AutomationEngine:
    """Central gateway coordinating safety, element validation, queueing, and UI control execution."""

    def __init__(self):
        self.config: Dict[str, Any] = {}
        self._load_config()

        self.mouse = MouseController(speed_multiplier=self.config.get("mouse_speed_multiplier", 1.0))
        self.keyboard = KeyboardController(typing_speed_multiplier=self.config.get("typing_speed_multiplier", 1.0))
        self.window = WindowController()

        self.safety = SafetyGuard(confidence_threshold=self.config.get("safety_coordinate_threshold", 0.8))
        self.validator = ActionValidator()
        self.rollback = RollbackManager(self.keyboard)
        self.queue = AutomationQueue()

        self._lock = threading.Lock()
        logger.info("[AutomationEngine] Subsystem initialized and configured.")

    def _load_config(self) -> None:
        """Loads configuration overrides from automation.yaml."""
        config_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
            "config",
            "automation.yaml"
        )
        if os.path.exists(config_path):
            try:
                with open(config_path, "r") as f:
                    self.config = yaml.safe_load(f) or {}
                logger.info(f"[AutomationEngine] Loaded configuration from {config_path}")
            except Exception as e:
                logger.warning(f"[AutomationEngine] Failed to parse config file: {e}")
        else:
            logger.info("[AutomationEngine] Config file not found. Using defaults.")

        # Enforce defaults if keys are missing
        self.config.setdefault("mouse_speed_multiplier", 1.0)
        self.config.setdefault("typing_speed_multiplier", 1.0)
        self.config.setdefault("retry_count", 3)
        self.config.setdefault("safety_coordinate_threshold", 0.8)

    def execute_action(self, action: AutomationAction) -> Dict[str, Any]:
        """
        Executes a single AutomationAction after validation checks.
        Handles pre-execution grounding and safety guard blocks.
        """
        start_time = time.time()
        logger.info(f"[AutomationEngine] Dispatching action '{action.type}' (ID: {action.id}) for execution...")

        # 1. Validation pipeline for target positioning (ActionValidator)
        elem_id = action.parameters.get("element_id", "")
        target = action.parameters.get("target", "")

        orig_x = action.parameters.get("x")
        orig_y = action.parameters.get("y")

        coords = (orig_x, orig_y) if orig_x is not None and orig_y is not None else None

        if coords and (elem_id or target):
            status, updated_coords = self.validator.validate_and_update(elem_id, target, coords)
            if status == "disappeared":
                logger.warning(f"[AutomationEngine] Aborting action '{action.type}': target disappeared from screen.")
                return {
                    "success": False,
                    "error": "Target UI element disappeared before execution.",
                    "duration": round(time.time() - start_time, 3)
                }
            coords = updated_coords

        # 2. Safety Check (SafetyGuard)
        if not self.safety.is_action_safe(action.type, coords, action.confidence):
            return {
                "success": False,
                "error": "Action blocked by SafetyGuard (unsafe coordinate or confidence below threshold).",
                "duration": round(time.time() - start_time, 3)
            }

        # 3. Execution Dispatcher
        success = False
        error_msg = ""
        verification_msg = ""

        try:
            if action.type == "click_element":
                if coords:
                    self.mouse.click(coords[0], coords[1])
                    success = True
                    verification_msg = f"Clicked coordinate {coords}"
                else:
                    error_msg = "Missing coordinates for click_element"

            elif action.type == "input_text":
                text = action.parameters.get("text", "")
                if coords:
                    self.mouse.click(coords[0], coords[1])
                    time.sleep(0.1)
                if len(text) > 15:
                    self.keyboard.paste_text(text)
                else:
                    self.keyboard.type_text(text)
                success = True
                verification_msg = f"Typed text into target"

            elif action.type == "press_key":
                key = action.parameters.get("key", "")
                self.keyboard.press_key(key)
                success = True
                verification_msg = f"Pressed key '{key}'"

            elif action.type == "hotkey":
                keys = action.parameters.get("keys", [])
                self.keyboard.send_shortcut(keys)
                success = True
                verification_msg = f"Triggered shortcut {keys}"

            elif action.type == "focus_window":
                hwnd = action.parameters.get("hwnd")
                if hwnd:
                    success = self.window.focus_window(hwnd)
                    verification_msg = f"Window {hwnd} focused"
                else:
                    error_msg = "Window handle (hwnd) not provided"

            elif action.type == "hover":
                if coords:
                    self.mouse.hover(coords[0], coords[1])
                    success = True
                    verification_msg = f"Hovered at {coords}"
                else:
                    error_msg = "Missing coordinates for hover"

            else:
                error_msg = f"Unknown automation action type: {action.type}"

        except Exception as e:
            logger.error(f"[AutomationEngine] Execution crashed: {e}", exc_info=True)
            error_msg = str(e)

        # 4. Log for Rollback if successful
        if success:
            self.rollback.log_action(action.type, action.parameters)

        duration = round(time.time() - start_time, 3)
        return {
            "success": success,
            "verification": verification_msg,
            "error": error_msg,
            "duration": duration
        }


# Singleton engine instance
_engine_instance: Optional[AutomationEngine] = None


def get_automation_engine() -> AutomationEngine:
    global _engine_instance
    if _engine_instance is None:
        _engine_instance = AutomationEngine()
    return _engine_instance


__all__ = [
    "AutomationAction",
    "AutomationEngine",
    "get_automation_engine",
]
