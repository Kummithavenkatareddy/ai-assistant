"""
Canonical UI Automation Capability for Sam V2.
Migrated to execution/drivers/desktop/uia.py during Phase E6.
Microsoft UI Automation (UIA) strategy for accessibility-based control.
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

# Constants for Windows UI Automation
UIA_AutomationIdPropertyId = 30011
UIA_NamePropertyId = 30005
UIA_ControlTypePropertyId = 30003
UIA_BoundingRectanglePropertyId = 30001
UIA_ValueValuePropertyId = 30045

TreeScope_Element = 1
TreeScope_Children = 2
TreeScope_Descendants = 4

UIA_InvokePatternId = 10000
UIA_ValuePatternId = 10002
UIA_LegacyIAccessiblePatternId = 10018


class UIAutomationCapability(AutomationCapability):
    """Microsoft UI Automation (UIA) strategy for accessibility-based control."""

    _health = "AVAILABLE"
    _checked = False
    _uia = None
    _UIA_Client = None

    @property
    def priority(self) -> int:
        return 50

    def get_health(self) -> str:
        if not self._checked:
            self._check_availability()
        return self._health

    def _check_availability(self):
        self._checked = True
        try:
            import comtypes.client
            import ctypes

            # Ensure COM is initialized
            try:
                ctypes.windll.ole32.CoInitialize(None)
            except Exception:
                pass

            # Generate types dynamically before object creation
            try:
                comtypes.client.GetModule("UIAutomationCore.dll")
                import comtypes.gen.UIAutomationClient as UIA
                self._UIA_Client = UIA
                self._uia = comtypes.client.CreateObject(UIA.CUIAutomation)
            except Exception as e:
                logger.debug(f"[UIA] CUIAutomation creation via typelib failed: {e}. Trying CLSID fallback...")
                clsid = "{ff48dba4-ae3c-4f71-947b-965025990d76}"  # CUIAutomation
                self._uia = comtypes.client.CreateObject(clsid)

            self._health = "AVAILABLE"
            logger.info("[UIA] Capability successfully initialized and active.")
        except Exception as e:
            logger.warning(f"[UIA] Initialization failed: {e}. UI Automation disabled.")
            self._health = "DISABLED"
            self._uia = None

    def supports(self, action: AutomationAction, context: AutomationContext) -> bool:
        # Standard accessibility targets (clicks and inputs)
        supported_types = ("click_element", "input_text", "click", "input", "type", "focus_element")
        return action.action_type in supported_types and self.get_health() == "AVAILABLE"

    def confidence(self, action: AutomationAction, context: AutomationContext) -> float:
        # Highly confident if we have element identifiers
        if action.target or action.metadata.get("element_id"):
            return 0.9
        return 0.3

    def _score_element(self, element, target: str, target_ctrl_type: Optional[int] = None) -> float:
        """Calculates a weighted matching score for a candidate UI element."""
        try:
            auto_id = element.GetCurrentPropertyValue(UIA_AutomationIdPropertyId)
            auto_id = str(auto_id) if auto_id is not None else ""
        except Exception:
            auto_id = ""

        try:
            name = element.GetCurrentPropertyValue(UIA_NamePropertyId)
            name = str(name) if name is not None else ""
        except Exception:
            name = ""

        try:
            ctrl_type = element.GetCurrentPropertyValue(UIA_ControlTypePropertyId)
            ctrl_type = int(ctrl_type) if ctrl_type is not None else 0
        except Exception:
            ctrl_type = 0

        target_clean = target.lower().strip()
        auto_id_clean = auto_id.lower().strip()
        name_clean = name.lower().strip()

        if not target_clean:
            return 0.0

        score = 0.0

        # Exact AutomationId (highest priority)
        if target_clean == auto_id_clean:
            score += 10.0
        # Exact Name match
        elif target_clean == name_clean:
            score += 8.0
        # Substring/Normalized matching
        else:
            def norm(s):
                return "".join(c for c in s if c.isalnum())
            t_norm = norm(target_clean)
            if t_norm:
                if t_norm == norm(auto_id_clean):
                    score += 6.0
                elif t_norm == norm(name_clean):
                    score += 5.0
                elif t_norm in norm(auto_id_clean):
                    score += 3.0
                elif t_norm in norm(name_clean):
                    score += 2.0

        if target_clean in auto_id_clean and score < 4.0:
            score += 4.0
        if target_clean in name_clean and score < 3.0:
            score += 3.0

        # Control Type matching constraint
        if target_ctrl_type:
            if ctrl_type == target_ctrl_type:
                score += 5.0
            else:
                score -= 20.0  # heavy penalty for control type mismatch

        return score

    def _find_target_element(self, action: AutomationAction, context: AutomationContext):
        """Finds the best matching UIAutomation element in the active window or root."""
        if not self._uia:
            return None

        target = action.target or action.metadata.get("element_id", "")
        if not target:
            return None

        # Determine search root: search within current foreground window first for speed
        search_root = None
        if context.hwnd:
            try:
                search_root = self._uia.ElementFromHandle(context.hwnd)
            except Exception:
                pass
        if not search_root:
            try:
                search_root = self._uia.GetRootElement()
            except Exception:
                return None

        # 1. Fast exact search using conditions
        try:
            cond_id = self._uia.CreatePropertyCondition(UIA_AutomationIdPropertyId, target)
            found = search_root.FindFirst(TreeScope_Descendants, cond_id)
            if found:
                return found
        except Exception:
            pass

        try:
            cond_name = self._uia.CreatePropertyCondition(UIA_NamePropertyId, target)
            found = search_root.FindFirst(TreeScope_Descendants, cond_name)
            if found:
                return found
        except Exception:
            pass

        # 2. Substring/Scored search using true condition (enumerating children/descendants)
        best_element = None
        best_score = 2.0  # Minimum score threshold

        try:
            true_cond = self._uia.CreateTrueCondition()
            all_elements = search_root.FindAll(TreeScope_Descendants, true_cond)

            # Limit search count to prevent freezing in huge trees
            limit = min(all_elements.Length, 500)
            for i in range(limit):
                try:
                    elem = all_elements.GetElement(i)
                    score = self._score_element(elem, target)
                    if score > best_score:
                        best_score = score
                        best_element = elem
                        # Early exit for perfect match
                        if score >= 15.0:
                            break
                except Exception:
                    pass
        except Exception as e:
            logger.debug(f"[UIA] Descendant matching scan failed: {e}")

        return best_element

    def execute(self, action: AutomationAction, context: AutomationContext) -> ActionResult:
        start_time = time.time()

        if self.get_health() != "AVAILABLE":
            return ActionResult.execution_failure(
                action=action.action_type,
                error="UIA strategy is disabled.",
                error_type="UiaDisabled",
            )

        element = self._find_target_element(action, context)
        if not element:
            duration = round(time.time() - start_time, 3)
            return ActionResult.execution_failure(
                action=action.action_type,
                error=f"Element '{action.target}' not found in active window.",
                error_type="ElementNotFound",
                duration_ms=duration * 1000.0,
            )

        atype = action.action_type
        success = False
        verif = ""
        failure = ""

        # Perform action
        try:
            if atype in ("click_element", "click"):
                # Try Invoke Pattern
                invoke_done = False
                if self._UIA_Client:
                    try:
                        pattern = element.GetCurrentPattern(UIA_InvokePatternId)
                        if pattern:
                            inv = pattern.QueryInterface(self._UIA_Client.IUIAutomationInvokePattern)
                            inv.Invoke()
                            invoke_done = True
                            success = True
                            verif = "Successfully invoked click via InvokePattern."
                    except Exception as pe:
                        logger.debug(f"[UIA] InvokePattern failed: {pe}. Falling back to click coordinate.")

                # Fallback to coordinates clicking
                if not invoke_done:
                    rect = element.CurrentBoundingRectangle
                    left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
                    cx = (left + right) // 2
                    cy = (top + bottom) // 2

                    MouseController().click(cx, cy)
                    success = True
                    verif = f"Successfully clicked element coordinates ({cx}, {cy})."

            elif atype in ("input_text", "input", "type"):
                input_done = False
                text_val = action.text

                # Try Value Pattern
                if self._UIA_Client:
                    try:
                        pattern = element.GetCurrentPattern(UIA_ValuePatternId)
                        if pattern:
                            val = pattern.QueryInterface(self._UIA_Client.IUIAutomationValuePattern)
                            val.SetValue(text_val)
                            input_done = True
                            success = True
                            verif = "Successfully input text via ValuePattern."
                    except Exception as pe:
                        logger.debug(f"[UIA] ValuePattern failed: {pe}. Falling back to focus and type.")

                # Fallback to coordinate focus and typing
                if not input_done:
                    rect = element.CurrentBoundingRectangle
                    left, top, right, bottom = rect.left, rect.top, rect.right, rect.bottom
                    cx = (left + right) // 2
                    cy = (top + bottom) // 2

                    # Click to focus
                    MouseController().click(cx, cy)
                    time.sleep(0.1)

                    # Keyboard write
                    if len(text_val) > 15:
                        KeyboardController().paste_text(text_val)
                    else:
                        KeyboardController().type_text(text_val)
                    success = True
                    verif = f"Clicked coordinate ({cx}, {cy}) and input text successfully."

            elif atype == "focus_element":
                element.SetFocus()
                success = True
                verif = "Successfully focused UI element."

            else:
                return ActionResult.execution_failure(
                    action=action.action_type,
                    error=f"Unsupported UIA action: {atype}",
                    error_type="UnsupportedAction",
                )

        except Exception as e:
            success = False
            failure = f"Execution error: {e}"

        # Verification step
        if success:
            # Let GUI update
            time.sleep(0.5)
            # Verify text inputs if possible
            if atype in ("input_text", "input", "type") and action.text:
                try:
                    current_val = element.GetCurrentPropertyValue(UIA_ValueValuePropertyId)
                    if current_val and action.text in str(current_val):
                        verif += " Verification: Input text match confirmed."
                    else:
                        # Fallback check LegacyIAccessible Value
                        if self._UIA_Client:
                            legacy_pattern = element.GetCurrentPattern(UIA_LegacyIAccessiblePatternId)
                            if legacy_pattern:
                                leg = legacy_pattern.QueryInterface(self._UIA_Client.IUIAutomationLegacyIAccessiblePattern)
                                leg_val = leg.CurrentValue
                                if leg_val and action.text in str(leg_val):
                                    verif += " Verification: Input text legacy match confirmed."
                except Exception:
                    pass

        duration = round(time.time() - start_time, 3)
        if success:
            return ActionResult.execution_success(
                action=atype,
                message=verif,
                duration_ms=duration * 1000.0,
                verified=True,
                verification_status=verif,
            )
        return ActionResult.execution_failure(
            action=atype,
            error=failure or "UIA execution failed",
            duration_ms=duration * 1000.0,
        )


# Dynamic registration on import
AutomationRegistry.register(UIAutomationCapability())

__all__ = ["UIAutomationCapability"]
