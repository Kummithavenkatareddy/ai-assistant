"""
SHIM: services/browser/chrome/chrome_controller.py
Phase E5 strangler-fig shim — delegates 100% to canonical execution/drivers/browser/chrome_window.py

DO NOT DELETE — this shim preserves all imports from:
  - services/browser/chrome/__init__.py
  - services/browser/search/adapters/*.py
  - tests/test_chrome_automation_phase2.py
  - browser/browser_controller.py
"""

from capabilities.browser.drivers.chrome_window import ChromeController, ChromeWindowDriver

__all__ = ["ChromeController", "ChromeWindowDriver"]
