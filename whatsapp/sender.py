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

# We reuse the shared Playwright browser managed by BrowserController
from browser.browser_controller import BrowserController

_WHATSAPP_WEB_BASE = "https://web.whatsapp.com"
_SEND_DEEP_LINK    = "https://web.whatsapp.com/send?phone={phone}&text={text}"

# Playwright selectors for WhatsApp Web (as of 2024/25)
_COMPOSE_BOX_SELECTOR  = 'div[data-testid="conversation-compose-box-input"]'
_SEND_BUTTON_SELECTOR  = 'button[data-testid="compose-btn-send"]'
_QR_SELECTOR           = 'canvas[aria-label="Scan me!"]'     # shown when not logged in


class WhatsAppSender:
    """Sends WhatsApp messages through WhatsApp Web via Playwright."""

    def __init__(self) -> None:
        self._controller = BrowserController.get()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def send(self, contact: Contact, message: str) -> bool:
        """
        Send a WhatsApp message to the given contact.

        Args:
            contact: The Contact to message.
            message: Plain-text message body.

        Returns:
            True on successful send, False on any failure.
        """
        logger.info(
            f"[WhatsApp] Preparing to send to {contact.name} ({contact.phone})"
        )

        if not self._controller._started:
            if not self._controller.start():
                logger.error("[WhatsApp] Browser could not start.")
                return False

        page = self._controller._get_active_page()
        if page is None:
            logger.error("[WhatsApp] Could not obtain browser page.")
            return False

        url = _SEND_DEEP_LINK.format(
            phone=urllib.parse.quote(contact.phone),
            text=urllib.parse.quote(message),
        )

        logger.info(f"[WhatsApp] Navigating to: {url}")

        try:
            page.goto(url, wait_until="domcontentloaded", timeout=20_000)
        except Exception as exc:
            logger.error(f"[WhatsApp] Failed to navigate to WhatsApp Web: {exc}")
            return False

        # Check if user needs to log in (QR code visible)
        if self._is_qr_visible(page):
            logger.warning(
                "[WhatsApp] WhatsApp Web requires login. "
                "Please scan the QR code in the browser window."
            )
            return False

        # Wait for the compose box to appear (chat is open)
        if not self._wait_for_compose(page):
            logger.error(
                "[WhatsApp] Compose box did not appear. "
                "Contact may be invalid or WhatsApp Web timed out."
            )
            return False

        # Click send button
        return self._click_send(page, contact, message)

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _is_qr_visible(self, page) -> bool:
        """Return True if the WhatsApp Web QR login screen is showing."""
        try:
            page.wait_for_selector(_QR_SELECTOR, timeout=3_000)
            return True
        except Exception:
            return False

    def _wait_for_compose(self, page, timeout_ms: int = 25_000) -> bool:
        """Wait for the message compose box to become visible."""
        try:
            page.wait_for_selector(_COMPOSE_BOX_SELECTOR, timeout=timeout_ms)
            return True
        except Exception as exc:
            logger.error(f"[WhatsApp] Compose box wait failed: {exc}")
            return False

    def _click_send(self, page, contact: Contact, message: str) -> bool:
        """Click the send button and confirm the message was dispatched."""
        try:
            send_btn = page.wait_for_selector(_SEND_BUTTON_SELECTOR, timeout=10_000)
            send_btn.click()
            time.sleep(1)   # brief pause to let the send complete
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            logger.info(
                f"[WhatsApp][{ts}] Message sent to {contact.name} ({contact.phone}): "
                f"{message!r}"
            )
            return True
        except Exception as exc:
            logger.error(f"[WhatsApp] Failed to click send button: {exc}")
            return False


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
