"""
WhatsApp message sender for Buddy.

Sends messages via WhatsApp Web using Playwright.

Deep-link used:
  https://web.whatsapp.com/send?phone=<E.164>&text=<encoded_message>

This opens the chat for the given phone number with the message pre-filled
in the compose box. The sender then clicks the send button.

Pre-requisite: User must be logged into WhatsApp Web in the Playwright
browser session before the first send. Buddy will navigate there and wait.
"""

from __future__ import annotations

import time
import urllib.parse
from datetime import datetime
from typing import Optional

from logs.logger import logger
from whatsapp.contacts import Contact, get_db

# We use native OS URI scheme and ctypes automation for WhatsApp Desktop
import os
import ctypes
from ctypes import wintypes


class WhatsAppSender:
    """Sends WhatsApp messages through the native WhatsApp Desktop App."""

    def __init__(self) -> None:
        pass

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def send(self, contact: Contact, message: str) -> bool:
        """
        Send a WhatsApp message to the given contact via WhatsApp Desktop.

        Args:
            contact: The Contact to message.
            message: Plain-text message body.

        Returns:
            True on successful launch and key simulation, False on any failure.
        """
        logger.info(
            f"[WhatsApp] Preparing to send to {contact.name} ({contact.phone}) via Desktop App"
        )

        # 1. Format the deep link URI
        # Note: phone number must be digits only (without leading +, brackets, dashes, etc.)
        # E.164 usually has +, e.g., +919876543210. The Desktop App expects just digits: 919876543210.
        clean_phone = "".join(filter(str.isdigit, contact.phone))
        
        encoded_message = urllib.parse.quote(message)
        uri = f"whatsapp://send?phone={clean_phone}&text={encoded_message}"

        # Check if WhatsApp process is running to determine wait time
        is_running = False
        try:
            import subprocess
            output = subprocess.check_output(
                'tasklist /FI "IMAGENAME eq WhatsApp.Root.exe" /NH',
                shell=True,
                stderr=subprocess.DEVNULL
            ).decode('utf-8', errors='ignore')
            if "WhatsApp.Root" in output:
                is_running = True
        except Exception:
            pass

        wait_time = 3.0 if is_running else 6.0
        logger.info(f"[WhatsApp] Launching URI: {uri} (is_running={is_running}, wait_time={wait_time}s)")

        try:
            os.startfile(uri)
        except Exception as exc:
            logger.error(f"[WhatsApp] Failed to launch WhatsApp URI: {exc}")
            return False

        # 2. Wait a brief moment for WhatsApp to open and load the chat
        logger.info(f"[WhatsApp] Waiting {wait_time} seconds for WhatsApp Desktop to load and focus...")
        time.sleep(wait_time)

        # 3. Bring WhatsApp window to foreground using Windows API
        if not self._focus_whatsapp():
            logger.warning("[WhatsApp] Could not find or focus WhatsApp window, proceeding anyway.")

        # 4. Simulate pressing the 'Enter' key to send the pre-filled message
        try:
            self._press_enter()
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            logger.info(
                f"[WhatsApp][{ts}] Message sent to {contact.name} ({contact.phone}): "
                f"{message!r}"
            )
            return True
        except Exception as exc:
            logger.error(f"[WhatsApp] Failed to simulate Enter keystroke: {exc}")
            return False

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _focus_whatsapp(self) -> bool:
        """Find the WhatsApp window and bring it to the foreground."""
        try:
            user32 = ctypes.windll.user32
            WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            
            whatsapp_hwnd = [0]
            
            def enum_callback(hwnd, lparam):
                if user32.IsWindowVisible(hwnd):
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length > 0:
                        buffer = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, buffer, length + 1)
                        title = buffer.value
                        
                        # Match window with title exactly "WhatsApp" or containing "whatsapp"
                        if title == "WhatsApp" or "whatsapp" in title.lower():
                            whatsapp_hwnd[0] = hwnd
                            return False # Stop enumeration
                return True

            user32.EnumWindows(WNDENUMPROC(enum_callback), 0)
            hwnd = whatsapp_hwnd[0]
            
            if hwnd != 0:
                # Restores and activates the window
                # SW_RESTORE = 9
                user32.ShowWindow(hwnd, 9)
                user32.SetForegroundWindow(hwnd)
                time.sleep(0.5) # let window draw
                return True
                
            return False
        except Exception as exc:
            logger.error(f"[WhatsApp] Error focusing window: {exc}")
            return False

    def _press_enter(self) -> None:
        """Simulate pressing the Enter key using standard Windows API."""
        user32 = ctypes.windll.user32
        
        # Virtual Key for Enter is 0x0D (VK_RETURN)
        # keybd_event(vk, scan, flags, extra_info)
        # Flags: 0 for key down, 2 (KEYEVENTF_KEYUP) for key up
        user32.keybd_event(0x0D, 0, 0, 0)
        time.sleep(0.05)
        user32.keybd_event(0x0D, 0, 2, 0)


# ---------------------------------------------------------------------------
# Module-level convenience functions
# ---------------------------------------------------------------------------

_sender: Optional[WhatsAppSender] = None


def _get_sender() -> WhatsAppSender:
    global _sender
    if _sender is None:
        _sender = WhatsAppSender()
    return _sender


def send_message(contact_name: str, message: str) -> tuple[bool, str]:
    """
    Look up a contact by name and send them a WhatsApp message.

    Args:
        contact_name: Name as spoken by the user (e.g. "Rahul").
        message:      The message body to send.

    Returns:
        Tuple of (success: bool, status_message: str) for voice feedback.
    """
    db = get_db()
    contact = db.find(contact_name)

    if contact is None:
        msg = f"I couldn't find a contact named {contact_name}."
        logger.warning(f"[WhatsApp] {msg}")
        return False, msg

    logger.info(
        f"[WhatsApp] Matched '{contact_name}' => {contact.name} ({contact.phone})"
    )

    sender = _get_sender()
    success = sender.send(contact, message)

    if success:
        status = f"Message sent to {contact.name}."
    else:
        status = (
            f"Failed to send message to {contact.name}. "
            "Please check that WhatsApp Web is open and you are logged in."
        )

    return success, status


def add_contact(name: str, phone: str, aliases: list[str] | None = None) -> bool:
    """Add or update a contact in the database."""
    return get_db().add(name, phone, aliases)


def list_contacts() -> list[Contact]:
    """Return all stored contacts."""
    return get_db().all()
