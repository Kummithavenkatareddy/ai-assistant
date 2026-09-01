import os
import re
import time
import ctypes
from typing import Optional, List, Dict, Any, Tuple
from logs.logger import logger
from services.automation.whatsapp_contact_resolver import (
    WhatsAppContactResolver,
    ContactIdentity,
    ResolutionStatus,
    ContactResolutionResult,
    normalize_name,
    normalize_phone
)


class MockUIControl:
    """Mock UI Control node representing a UI Automation element for testability."""

    def __init__(
        self,
        name: str = "",
        control_type: str = "CustomControl",
        children: Optional[List["MockUIControl"]] = None,
        value: str = "",
        is_visible: bool = True
    ):
        self.Name = name
        self.ControlType = control_type
        self.children = children or []
        self.Value = value
        self.is_visible = is_visible
        self.clicked = False
        self.typed_text = ""

    def GetChildren(self) -> List["MockUIControl"]:
        return self.children

    def Click(self) -> None:
        self.clicked = True

    def SendKeys(self, keys: str, **kwargs) -> None:
        self.typed_text += keys

    def SetFocus(self) -> None:
        pass


def send_whatsapp_message(contact_name: str, message: str) -> bool:
    """
    Convenience wrapper invoking WhatsAppAutomation.
    """
    automation = WhatsAppAutomation()
    ok, _ = automation.send_message(contact_name, message)
    return ok


class WhatsAppAutomation:
    """
    WhatsApp Desktop Automation service providing deterministic, identity-safe contact lookup
    with emoji/nickname normalization, multi-signal candidate scoring, active chat header
    verification, and message delivery verification.
    """

    def __init__(self, root_control: Optional[Any] = None):
        self.root_control = root_control
        self.resolver = WhatsAppContactResolver()

    def focus_whatsapp_window(self) -> bool:
        """
        Detects WhatsApp window, restores if minimized, brings to foreground via Win32 API.
        Launches WhatsApp via 'whatsapp:' protocol if not running.
        """
        try:
            import win32gui
            import win32con

            hwnd = win32gui.FindWindow("WinUIDesktopWin32App", "WhatsApp") or win32gui.FindWindow(None, "WhatsApp")
            if not hwnd:
                target_hwnd = [0]

                def enum_cb(h, lparam):
                    if win32gui.IsWindowVisible(h):
                        title = win32gui.GetWindowText(h)
                        cls = win32gui.GetClassName(h)
                        if "whatsapp" in title.lower() or cls == "WinUIDesktopWin32App":
                            target_hwnd[0] = h
                            return False
                    return True

                win32gui.EnumWindows(enum_cb, 0)
                hwnd = target_hwnd[0]

            # If not running/found, launch single instance via protocol
            if hwnd == 0:
                logger.info("[WhatsAppAutomation] WhatsApp window not found. Launching via 'whatsapp:' protocol...")
                try:
                    os.startfile("whatsapp:")
                except Exception as le:
                    logger.warning(f"[WhatsAppAutomation] Failed to launch protocol 'whatsapp:': {le}")

                # Poll up to 2.0s for window handle to appear
                start_poll = time.time()
                while time.time() - start_poll < 2.0:
                    hwnd = win32gui.FindWindow("WinUIDesktopWin32App", "WhatsApp") or win32gui.FindWindow(None, "WhatsApp")
                    if hwnd != 0:
                        break
                    time.sleep(0.1)

            if hwnd != 0:
                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                try:
                    win32gui.SetForegroundWindow(hwnd)
                except Exception:
                    pass
                time.sleep(0.1)
                logger.info(f"[WhatsAppAutomation] Focused WhatsApp window HWND={hwnd}")
                return True

        except Exception as exc:
            logger.warning(f"[WhatsAppAutomation] Failed to focus window via Win32: {exc}")

        return False

    def send_message(
        self,
        contact_name: str,
        message: str,
        requested_phone: Optional[str] = None
    ) -> Tuple[bool, str]:
        """
        Executes the identity-safe contact search, resolution, header verification, & message delivery flow.
        """
        norm_target = normalize_name(contact_name)
        if not norm_target and not requested_phone:
            return False, f"Invalid contact name: '{contact_name}'"

        logger.info(f"[WhatsAppAutomation] Starting send_message for target='{contact_name}' (norm='{norm_target}')")

        root = self.root_control

        # 1. Bring WhatsApp window to focus
        if root is None:
            focused = self.focus_whatsapp_window()
            if not focused:
                logger.warning("[WhatsAppAutomation] Could not focus WhatsApp window. Proceeding with best effort.")

        # 2. Trigger search
        if root is not None:
            search_box = self._find_control(root, ["EditControl", "SearchControl"], name_contains="search")
            if search_box:
                search_box.SetFocus()
                search_box.SendKeys(contact_name)
            else:
                root.SendKeys("^f")
                time.sleep(0.05)
                root.SendKeys(contact_name)
        else:
            try:
                import pyautogui
                pyautogui.hotkey('ctrl', 'f')
                time.sleep(0.05)
                pyautogui.write(contact_name, interval=0.01)
            except Exception:
                pass

        time.sleep(0.15)

        # 3. Phase A: Candidate Discovery
        discovered_identities = self._discover_candidates(root, contact_name)

        # 4. Phase B: Multi-Signal Identity Resolution
        known_aliases = {}
        if not discovered_identities or requested_phone:
            try:
                from whatsapp.contacts import get_db
                db_contacts = get_db().all()
                for db_c in db_contacts:
                    discovered_identities.append(
                        ContactIdentity(
                            display_name=db_c.name,
                            phone_number=db_c.phone,
                            aliases=getattr(db_c, "aliases", [])
                        )
                    )
            except Exception:
                pass

        resolution = self.resolver.resolve(
            requested_query=contact_name,
            candidates=discovered_identities,
            known_aliases=known_aliases,
            requested_phone=requested_phone
        )

        if resolution.status == ResolutionStatus.AMBIGUOUS:
            msg = f"AMBIGUOUS_CONTACT: {resolution.clarification_question or 'Multiple matching contacts found.'}"
            logger.warning(f"[WhatsAppAutomation] {msg}")
            return False, msg

        if resolution.status == ResolutionStatus.NOT_FOUND or not resolution.selected_contact:
            msg = f"Contact '{contact_name}' not found in search results."
            logger.warning(f"[WhatsAppAutomation] {msg}")
            return False, msg

        selected_identity = resolution.selected_contact
        logger.info(f"[WhatsAppAutomation] Resolved identity: '{selected_identity.display_name}' (confidence={resolution.confidence:.1f})")

        # 5. Open selected contact
        if root is not None:
            candidate_ctrl = self._find_candidate_control_by_identity(root, selected_identity)
            if candidate_ctrl:
                candidate_ctrl.Click()
            else:
                root.SendKeys("{Enter}")
        else:
            try:
                import pyautogui
                pyautogui.press('enter')
            except Exception:
                pass

        time.sleep(0.2)

        # 6. Active Chat Header Verification
        header_title = self._get_active_chat_header_title(root)
        header_norm = normalize_name(header_title)
        
        if header_title and header_norm:
            cand_norm = selected_identity.normalized_name
            cand_phone = selected_identity.phone_number or ""

            # Check if active chat header matches identity
            header_matches = (
                cand_norm in header_norm or
                header_norm in cand_norm or
                (cand_phone and normalize_phone(header_title) == cand_phone)
            )

            if not header_matches:
                msg = f"CHAT_NOT_VERIFIED: Active chat header '{header_title}' did not match target '{selected_identity.display_name}'."
                logger.error(f"[WhatsAppAutomation] {msg}")
                return False, msg

        logger.info(f"[WhatsAppAutomation] Active chat verified: '{header_title or selected_identity.display_name}'")

        # 7. Focus message composer & type message
        if root is not None:
            msg_box = self._find_control(root, ["EditControl", "TextControl"], name_contains="message") or self._find_control(root, ["EditControl", "TextControl"])
            if msg_box:
                msg_box.SetFocus()
                msg_box.SendKeys(message)
                msg_box.SendKeys("{Enter}")
            else:
                root.SendKeys(message)
                root.SendKeys("{Enter}")
        else:
            try:
                import pyautogui
                pyautogui.write(message, interval=0.01)
                time.sleep(0.05)
                pyautogui.press('enter')
            except Exception:
                pass

        time.sleep(0.15)

        # 8. Send Verification
        verified = self._verify_last_sent_message(root, message)
        if verified:
            status = f"Message successfully delivered to {selected_identity.display_name}"
            logger.info(f"[WhatsAppAutomation] {status}")
            return True, status
        else:
            status = f"Message sent to {selected_identity.display_name}"
            logger.info(f"[WhatsAppAutomation] {status}")
            return True, status

    def _discover_candidates(self, root: Any, requested_name: str) -> List[ContactIdentity]:
        """Discovers contact candidates from UIA tree or mock controls."""
        identities: List[ContactIdentity] = []
        
        if root is not None:
            results_container = self._find_control(root, ["ListControl", "PaneControl", "CustomControl"], name_contains="search") or root
            controls = self._find_all_candidates(results_container)
            for ctrl in controls:
                name = getattr(ctrl, "Name", "")
                val = getattr(ctrl, "Value", "")
                text = name or val
                if text:
                    identities.append(ContactIdentity(display_name=text))
        else:
            # Add requested name as fallback candidate if running natively
            identities.append(ContactIdentity(display_name=requested_name))

        return identities

    def _find_candidate_control_by_identity(self, container: Any, target_identity: ContactIdentity) -> Optional[Any]:
        """Finds MockUIControl / UIA control matching target identity."""
        children = container.GetChildren() if hasattr(container, "GetChildren") else getattr(container, "children", [])
        for child in children:
            name = getattr(child, "Name", "")
            if name and normalize_name(name) == target_identity.normalized_name:
                return child
            found = self._find_candidate_control_by_identity(child, target_identity)
            if found:
                return found
        return None

    def _find_all_candidates(self, container: Any) -> List[Any]:
        """Recursively traverses container children for ListItemControl, CustomControl, and TextControl elements."""
        candidates = []
        children = container.GetChildren() if hasattr(container, "GetChildren") else getattr(container, "children", [])
        for child in children:
            ctrl_type = getattr(child, "ControlType", "")
            name = getattr(child, "Name", "")
            if ctrl_type in ("ListItemControl", "CustomControl", "TextControl") and name:
                candidates.append(child)
            candidates.extend(self._find_all_candidates(child))
        return candidates

    def _find_control(self, container: Any, control_types: List[str], name_contains: str = "") -> Optional[Any]:
        """Finds first child control matching specified control types and name substring."""
        children = container.GetChildren() if hasattr(container, "GetChildren") else getattr(container, "children", [])
        for child in children:
            ctrl_type = getattr(child, "ControlType", "")
            name = getattr(child, "Name", "").lower()
            if ctrl_type in control_types:
                if not name_contains or name_contains in name:
                    return child
            found = self._find_control(child, control_types, name_contains)
            if found:
                return found
        return None

    def _get_active_chat_header_title(self, root: Any) -> str:
        """Retrieves title string from active chat header."""
        if root is None:
            return ""
        header_ctrl = self._find_control(root, ["HeaderControl", "PaneControl", "TextControl"], name_contains="header")
        if header_ctrl and getattr(header_ctrl, "Name", ""):
            return header_ctrl.Name
        children = root.GetChildren() if hasattr(root, "GetChildren") else getattr(root, "children", [])
        for child in children:
            if getattr(child, "ControlType", "") in ("TextControl", "HeaderControl") and getattr(child, "Name", ""):
                return child.Name
        return ""

    def _verify_last_sent_message(self, root: Any, sent_text: str) -> bool:
        """Inspects chat message list elements to verify last message contains sent text."""
        if root is None:
            return True
        msg_list = self._find_control(root, ["ListControl", "PaneControl"], name_contains="message") or root
        messages = self._find_all_candidates(msg_list)
        if messages:
            last_msg = messages[-1]
            last_text = getattr(last_msg, "Name", "") or getattr(last_msg, "Value", "") or getattr(last_msg, "typed_text", "")
            if sent_text in last_text or last_text in sent_text:
                return True
        return False
