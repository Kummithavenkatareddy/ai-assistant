"""
Production Smoke Test for browser.open -> https://www.google.com
Validates that BrowserOpenTool routes through BrowserTaskManager,
initiates session & page registration, and reaches [BROWSER_LOOP] OBSERVE.
"""
import sys
import logging
from capabilities.browser.task_manager import get_browser_task_manager
from execution.adapters.browser import BrowserOpenTool

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] (%(filename)s:%(lineno)d): %(message)s")

from capabilities.browser.observation_provider import TestBrowserObservationProvider, RealBrowserObservationProvider

btm = get_browser_task_manager()
btm.observation_provider = TestBrowserObservationProvider(
    html="<html><head><title>Google</title></head><body><input id='q' name='q' title='Search' /><button id='search'>Google Search</button></body></html>",
    url="https://www.google.com",
    title="Google",
)

tool = BrowserOpenTool()
res = tool.execute({"url": "https://www.google.com"})

print("\n=== SMOKE TEST EXECUTION RESULT ===")
print(f"Success: {res.success}")
print(f"Action: {res.action}")
print(f"Message: {res.message}")
print(f"Data: {res.data}")
print(f"Verified: {res.verified}")
print(f"Verification Status: {res.verification_status}")

obs = btm.get_active_observation()
print(f"\nActive Observation: {obs.observation_id if obs else None}")
if obs:
    print(f"Page Identity: {obs.page_identity}")
    print(f"Interactive Elements Count: {len(obs.interactive_elements)}")
    for el in obs.interactive_elements:
        print(f"  - Element: {el.element_id} ({el.tag}, name={el.name})")

btm.observation_provider = RealBrowserObservationProvider()
sys.exit(0 if res.success else 1)
