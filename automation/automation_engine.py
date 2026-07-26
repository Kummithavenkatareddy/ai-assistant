"""
Automation Engine module.
The single interface allowed to interact with Windows. Orchestrates controllers, validation, and rollbacks.
"""

import os
import yaml
import time
import threading
from typing import Dict, Any, Optional, Tuple, List
from logs.logger import logger

from automation.mouse_controller import MouseController
from automation.keyboard_controller import KeyboardController
from automation.window_controller import WindowController
from automation.safety_guard import SafetyGuard
from automation.action_validator import ActionValidator
from automation.rollback_manager import RollbackManager
from automation.automation_queue import AutomationQueue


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
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 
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
        
        coords = None
        if orig_x is not None and orig_y is not None:
            coords = (int(orig_x), int(orig_y))
            
        # If element search is needed or re-validation is possible
        if elem_id or target:
            original_pt = coords or (0, 0)
            status, verified_pt = self.validator.validate_and_update(elem_id, target, original_pt)
            if status == "disappeared":
                logger.warning(f"[AutomationEngine] Blocked action '{action.type}' — target element disappeared.")
                return {
                    "success": False,
                    "failure_reason": f"Target element '{target}' is no longer visible on screen.",
                    "verification": "Execution aborted by validator."
                }
            elif status == "moved":
                coords = verified_pt
                action.parameters["x"], action.parameters["y"] = coords
                
        # 2. Safety evaluations (SafetyGuard)
        if not self.safety.is_action_safe(action.type, coords, action.confidence):
            return {
                "success": False,
                "failure_reason": "SafetyGuard blocked execution. Low confidence or invalid bounds.",
                "verification": "Safety check block."
            }
            
        # 3. Log state change footprint before action (screen state hashes)
        pre_hash = ""
        try:
            from core.vision_manager import get_vision_manager
            # Cache check or get latest screenshot
            shot = get_vision_manager().get_latest_screenshot()
            if shot:
                pre_hash = self.safety.calculate_screen_hash(shot)
        except Exception:
            pass
            
        # Log action to rollback stack prior to execution
        self.rollback.log_action(action.type, action.parameters)
        
        # 4. Route and execute through mouse, keyboard, or window controllers
        success = False
        reason = ""
        verif = ""
        
        try:
            success, verif, reason = self._dispatch_control_action(action, coords)
        except Exception as e:
            success = False
            reason = f"Execution exception: {e}"
            logger.error(f"[AutomationEngine] Execution crashed: {e}")
            
        # 5. Recovery re-observe and retry loops if failed
        retry_max = self.config.get("retry_count", 3)
        retries = 0
        while not success and retries < retry_max:
            retries += 1
            logger.info(f"[AutomationEngine] Execution failed. Attempting recovery retry {retries}/{retry_max}...")
            time.sleep(0.5)
            # Re-observe target grounding
            if elem_id or target:
                original_pt = coords or (0, 0)
                status, verified_pt = self.validator.validate_and_update(elem_id, target, original_pt)
                if status != "disappeared":
                    coords = verified_pt
                    action.parameters["x"], action.parameters["y"] = coords
                    
            try:
                success, verif, reason = self._dispatch_control_action(action, coords)
            except Exception as e:
                success = False
                reason = f"Execution exception during retry: {e}"
                
        # Get after-state screenshot hash
        post_hash = ""
        try:
            get_vision_manager().invalidate_cache()
            shot = get_vision_manager().describe_screen() # Refreshes screen
            latest = get_vision_manager().get_latest_screenshot()
            if latest:
                post_hash = self.safety.calculate_screen_hash(latest)
        except Exception:
            pass
            
        duration = round(time.time() - start_time, 3)
        logger.info(
            f"[AutomationEngine] Execution finished | success={success} | "
            f"duration={duration}s | pre_hash={pre_hash} | post_hash={post_hash}"
        )
        
        return {
            "success": success,
            "verification": verif or (f"Executed {action.type} successfully." if success else f"Execution failed: {reason}"),
            "failure_reason": reason,
            "execution_time": duration,
            "pre_state_hash": pre_hash,
            "post_state_hash": post_hash
        }

    def _dispatch_control_action(self, action: AutomationAction, coords: Optional[Tuple[int, int]]) -> Tuple[bool, str, str]:
        """Directs the action coordinates or keys to the matching OS controller."""
        atype = action.type.lower().strip()
        params = action.parameters
        
        # --- Mouse actions ---
        if atype == "click_element":
            if not coords:
                return False, "", "No target coordinates resolved."
            self.mouse.click(coords[0], coords[1])
            return True, f"Clicked element coordinates {coords}.", ""
            
        elif atype == "double_click":
            if not coords:
                return False, "", "No target coordinates resolved."
            self.mouse.double_click(coords[0], coords[1])
            return True, f"Double-clicked element coordinates {coords}.", ""
            
        elif atype == "drag_drop":
            sx = int(params.get("start_x", 0))
            sy = int(params.get("start_y", 0))
            ex = int(params.get("end_x", 0))
            ey = int(params.get("end_y", 0))
            self.mouse.drag_to(sx, sy, ex, ey)
            return True, f"Dragged from ({sx}, {sy}) to ({ex}, {ey}).", ""
            
        elif atype == "scroll":
            amount = int(params.get("amount", -100))
            self.mouse.scroll(amount)
            return True, f"Scrolled wheel amount {amount}.", ""
            
        elif atype == "hover":
            if not coords:
                return False, "", "No target coordinates resolved."
            duration = float(params.get("duration", 1.0))
            self.mouse.hover(coords[0], coords[1], duration)
            return True, f"Hovered cursor over {coords}.", ""
            
        # --- Keyboard actions ---
        elif atype == "input_text":
            text = params.get("text", "")
            # If coordinates are provided, click first to focus
            if coords:
                self.mouse.click(coords[0], coords[1])
            
            # Use paste for long text or type for short/natural simulation
            if len(text) > 15:
                self.keyboard.paste_text(text)
            else:
                self.keyboard.type_text(text)
            return True, f"Typed text inputs successfully.", ""
            
        elif atype == "press_key":
            key = params.get("key", "")
            self.keyboard.press_key(key)
            return True, f"Pressed key '{key}'.", ""
            
        elif atype == "send_shortcut":
            hotkeys = params.get("hotkeys", [])
            self.keyboard.send_shortcut(hotkeys)
            return True, f"Executed shortcut {hotkeys}.", ""
            
        # --- Window actions ---
        elif atype == "focus_window":
            title = params.get("title", "")
            hwnd = params.get("hwnd")
            if not hwnd and title:
                hwnd = self.window.find_window_by_title(title)
            if hwnd:
                ok = self.window.focus_window(hwnd)
                return ok, f"Focused window hwnd={hwnd}.", "" if ok else "Focus window failed."
            return False, "", f"Window '{title}' handle not found."
            
        elif atype == "maximize_window":
            title = params.get("title", "")
            hwnd = self.window.find_window_by_title(title)
            if hwnd:
                ok = self.window.maximize_window(hwnd)
                return ok, f"Maximized window.", ""
            return False, "", "Window handle not found."
            
        elif atype == "minimize_window":
            title = params.get("title", "")
            hwnd = self.window.find_window_by_title(title)
            if hwnd:
                ok = self.window.minimize_window(hwnd)
                return ok, f"Minimized window.", ""
            return False, "", "Window handle not found."

        # --- Browser actions ---
        elif atype == "browser_open":
            url = params.get("url", "")
            import webbrowser
            webbrowser.open(url)
            return True, f"Opened browser URL '{url}'.", ""

        # --- Folder actions ---
        elif atype == "open_folder":
            path = params.get("path", "")
            if os.path.exists(path):
                os.startfile(path)
                return True, f"Opened folder path '{path}'.", ""
            return False, "", f"Folder path '{path}' does not exist."
            
        return False, "", f"Unsupported action type '{atype}'"


# ── Singleton ────────────────────────────────────────────────────────────────

_instance: Optional[AutomationEngine] = None
_instance_lock = threading.Lock()


def get_automation_engine() -> AutomationEngine:
    """Returns the global AutomationEngine singleton."""
    global _instance
    if _instance is None:
        with _instance_lock:
            if _instance is None:
                _instance = AutomationEngine()
    return _instance
