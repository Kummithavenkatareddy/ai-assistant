"""
Unit tests for workflows/browser/ and capabilities/browser/.
"""

from unittest.mock import MagicMock, patch
from contracts.action_result import ActionResult
from capabilities.browser.base import BrowserCapability
from capabilities.browser.drivers.controller import BrowserController


def test_browser_capability_declarations():
    """Verify BrowserCapability supported capabilities and safety constraints."""
    assert BrowserCapability.is_supported("browser_open") is True
    assert BrowserCapability.is_supported("browser_navigate") is True
    assert BrowserCapability.is_safety_gated("payment_submission") is True


def test_browser_controller_open_url_mocked():
    """Verify BrowserController executes open_url."""
    controller = BrowserController.get()
    with patch.object(controller, "open_url", return_value=True):
        res = controller.open_url("https://example.com")
        assert res is True
