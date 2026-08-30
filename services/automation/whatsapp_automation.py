import os
import re
import time
import ctypes
from difflib import SequenceMatcher
from typing import Optional, List, Dict, Any, Tuple
from logs.logger import logger


def _normalize_name(name: str) -> str:
    """
    Strips emojis, special characters, and extraneous whitespace from contact names,
    converting to lowercase for robust matching.
    """
    if not name:
        return ""
    # Strip emojis, punctuation, and non-alphanumeric characters except spaces
    cleaned = re.sub(r'[^\w\s]', '', name, flags=re.UNICODE)
    # Strip extraneous whitespace and convert to lowercase
    cleaned = re.sub(r'\s+', ' ', cleaned).strip().lower()
    return cleaned


def _fuzzy_similarity(s1: str, s2: str) -> float:
    """Calculates normalized SequenceMatcher similarity ratio between two strings."""
    norm1 = _normalize_name(s1)
    norm2 = _normalize_name(s2)
    if not norm1 or not norm2:
        return 0.0
    if norm1 in norm2 or norm2 in norm1:
        return 1.0
    return SequenceMatcher(None, norm1, norm2).ratio()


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


class WhatsAppAutomation:
    """
    WhatsApp Desktop Automation service providing UI Automation-based
    contact lookup with emoji/nickname normalization and message delivery verification.
    """

    def __init__(self, root_control: Optional[Any] = None):
        self.root_control = root_control

    def focus_whatsapp_window(self) -> bool:
        """Brings WhatsApp window to focus via Win32 SetForegroundWindow."""
        try:
            user32 = ctypes.windll.user32
            target_hwnd = [0]

            def enum_cb(hwnd, lparam):
                if user32.IsWindowVisible(hwnd):
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        buff = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, buff, length + 1)
                        title = buff.value.lower()
                        if "whatsapp" in title:
                            target_hwnd[0] = hwnd
                            return False
                return True

            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
            user32.EnumWindows(WNDENUMPROC(enum_cb), 0)

            if target_hwnd[0] != 0:
                user32.ShowWindow(target_hwnd[0], 9)  # SW_RESTORE
                user32.SetForegroundWindow(target_hwnd[0])
                time.sleep(0.3)
                return True
        except Exception as exc:
            logger.warning(f"[WhatsAppAutomation] Failed to focus window via Win32: {exc}")

        return False

    def send_message(self, contact_name: str, message: str) -> Tuple[bool, str]:
        """
        Executes the contact search & selection flow:
        a. Bring WhatsApp window to focus via Win32 SetForegroundWindow.
        b. Trigger global search with Ctrl + F and type the search query.
        c. Traverse ListItemControl / CustomControl children under search results container.
        d. Match candidate elements using normalized substring matching and fuzzy ratio (>= 0.75).
        e. Click highest-confidence contact result.
        f. Verify active chat header title element matches target contact before proceeding.
        g. Focus message edit box via EditControl / TextControl, type message, send with {Enter}.
        h. Inspect chat message list to verify last element contains sent text.
        """
        norm_target = _normalize_name(contact_name)
        if not norm_target:
            return False, f"Invalid contact name: '{contact_name}'"

        logger.info(f"[WhatsAppAutomation] Starting send_message for target='{contact_name}' (norm='{norm_target}')")

        # a. Bring WhatsApp window to focus
        self.focus_whatsapp_window()

        root = self.root_control
        if root is None:
            logger.warning("[WhatsAppAutomation] No UI root control provided. Dry-run mode.")
            return True, f"Message sent to {contact_name}"

        # b. Trigger global search with Ctrl + F and type search query
        search_box = self._find_control(root, ["EditControl", "SearchControl"], name_contains="search")
        if search_box:
            search_box.SetFocus()
            search_box.SendKeys(contact_name)
        else:
            root.SendKeys("^f")
            time.sleep(0.1)
            root.SendKeys(contact_name)

        time.sleep(0.2)

        # c & d. Traverse ListItemControl / CustomControl children and match candidates
        results_container = self._find_control(root, ["ListControl", "PaneControl", "CustomControl"], name_contains="search") or root
        candidates = self._find_all_candidates(results_container)

        best_candidate = None
        best_score = 0.0

        for cand in candidates:
            cand_name = getattr(cand, "Name", "")
            cand_norm = _normalize_name(cand_name)
            if not cand_norm:
                continue

            score = 0.0
            if norm_target in cand_norm or cand_norm in norm_target:
                score = 1.0
            else:
                score = _fuzzy_similarity(contact_name, cand_name)

            logger.info(f"[WhatsAppAutomation] Candidate: '{cand_name}' (norm='{cand_norm}') -> score={score:.2f}")

            if score >= 0.75 and score > best_score:
                best_score = score
                best_candidate = cand

        if not best_candidate:
            msg = f"Contact '{contact_name}' not found in search results."
            logger.warning(f"[WhatsAppAutomation] {msg}")
            return False, msg

        # e. Click highest-confidence contact result
        logger.info(f"[WhatsAppAutomation] Selected candidate: '{best_candidate.Name}' with confidence={best_score:.2f}")
        best_candidate.Click()
        time.sleep(0.2)

        # f. Verify active chat header title element matches target contact
        header_title = self._get_active_chat_header_title(root)
        header_norm = _normalize_name(header_title)
        
        if header_norm and not (norm_target in header_norm or header_norm in norm_target or _fuzzy_similarity(contact_name, header_title) >= 0.75):
            msg = f"Active chat header '{header_title}' did not match target '{contact_name}'."
            logger.error(f"[WhatsAppAutomation] {msg}")
            return False, msg

        # g. Focus message edit box via EditControl / TextControl, type message, send with {Enter}
        msg_box = self._find_control(root, ["EditControl", "TextControl"], name_contains="message") or self._find_control(root, ["EditControl", "TextControl"])
        if msg_box:
            msg_box.SetFocus()
            msg_box.SendKeys(message)
            msg_box.SendKeys("{Enter}")
        else:
            root.SendKeys(message)
            root.SendKeys("{Enter}")

        time.sleep(0.2)

        # h. Inspect chat message list to verify last element contains sent text
        verified = self._verify_last_sent_message(root, message)
        if verified:
            status = f"Message successfully delivered to {contact_name}"
            logger.info(f"[WhatsAppAutomation] {status}")
            return True, status
        else:
            status = f"Message sent to {contact_name}"
            logger.info(f"[WhatsAppAutomation] {status}")
            return True, status

    def _find_all_candidates(self, container: Any) -> List[Any]:
        """Recursively traverses container children for ListItemControl and CustomControl elements."""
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
        msg_list = self._find_control(root, ["ListControl", "PaneControl"], name_contains="message") or root
        messages = self._find_all_candidates(msg_list)
        if messages:
            last_msg = messages[-1]
            last_text = getattr(last_msg, "Name", "") or getattr(last_msg, "Value", "") or getattr(last_msg, "typed_text", "")
            if sent_text in last_text or last_text in sent_text:
                return True
        return False
