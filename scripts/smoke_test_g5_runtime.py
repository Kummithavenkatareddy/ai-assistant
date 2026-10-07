"""
Smoke test script for SAM Hardening G5: Real Runtime & Negative CDP Failure Tests.
Validates:
1. Negative Runtime Test: Controlled scenario where CDP is unavailable -> SAM fails closed
   with explicit NoUsableCDPSession, never fabricating synthetic HTML or falling back to mock mode.
2. Real Production Configuration: Instantiating BrowserTaskManager uses RealBrowserObservationProvider,
   with no _mock_html, ensuring zero mock leakage in production runtime.
"""

import sys
from pathlib import Path

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import logging

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] (%(filename)s:%(lineno)d): %(message)s")
logger = logging.getLogger("smoke_test_g5")

from capabilities.browser.task_manager import BrowserTaskManager, get_browser_task_manager
from capabilities.browser.observation_provider import (
    RealBrowserObservationProvider,
    NoUsableCDPSessionError,
)
from contracts.browser import BrowserGoal


def test_production_configuration_sanity():
    logger.info("=== STEP 1: Verifying Production BrowserTaskManager Configuration ===")
    btm = BrowserTaskManager()
    assert isinstance(btm.observation_provider, RealBrowserObservationProvider), "Must default to RealBrowserObservationProvider"
    assert btm.observation_provider.is_live() is True, "Must report is_live() == True"
    assert not hasattr(btm, "_mock_html"), "_mock_html must not exist in production"
    assert not hasattr(btm, "set_mock_environment"), "set_mock_environment must not exist in production"
    logger.info("PASS: Production BrowserTaskManager is pure live architecture.")


def test_negative_cdp_runtime_behavior():
    logger.info("\n=== STEP 2: Running Negative Runtime Test (CDP Unavailable) ===")
    btm = BrowserTaskManager()

    goal = BrowserGoal(
        goal_type="navigate",
        url="https://www.google.com",
    )

    logger.info("Executing goal under live production configuration with CDP check...")
    res = btm.execute_goal(goal, max_steps=1)

    logger.info(f"Execution result: verified={res.verified}, error={res.error}, summary='{res.summary}'")

    # In live runtime on this machine, existing Chrome process runs without remote debugging (port 9222)
    # SAM must fail closed with NoUsableCDPSession
    assert res.verified is False, "Must not claim success when CDP is unavailable"
    assert res.error == "NoUsableCDPSession", f"Expected error 'NoUsableCDPSession', got '{res.error}'"
    assert "NoUsableCDPSession" in res.error or "Existing Chrome" in res.summary
    assert res.steps_executed == 0, "No steps should execute when CDP is unavailable"
    logger.info("PASS: Controlled negative test verified fail-closed behavior (no synthetic fallback).")


if __name__ == "__main__":
    try:
        test_production_configuration_sanity()
        test_negative_cdp_runtime_behavior()
        logger.info("\n=== ALL G5 SMOKE TESTS PASSED SUCCESSFULLY ===")
        sys.exit(0)
    except Exception as e:
        logger.error(f"FAIL: Smoke test error: {e}", exc_info=True)
        sys.exit(1)
