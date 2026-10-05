"""
Production Smoke Test for BrowserTaskManager with Chrome CDP Attachment.
scratch/run_production_smoke_test.py

Executes:
BrowserGoal: search Google for "Salaar IMDB rating"
Verifies that BrowserTaskManager enters the real closed loop:
OBSERVE -> CONTEXT_BUILT -> DECISION -> VALIDATED -> ACT -> RE_OBSERVE -> VERIFY -> CHECKPOINT
"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from contracts.browser import BrowserGoal
from capabilities.browser.task_manager import get_browser_task_manager

def main():
    print("=== PRODUCTION BROWSER SMOKE TEST START ===")
    btm = get_browser_task_manager()
    btm.clear_mock_environment()

    goal = BrowserGoal(
        goal_type="search",
        query="Salaar IMDB rating",
        platform="google",
    )

    print(f"[TEST] Executing goal: {goal}")
    result = btm.execute_goal(goal, max_steps=5)

    print("=== PRODUCTION BROWSER SMOKE TEST RESULT ===")
    print(f"Summary: {result.summary}")
    print(f"Verified: {result.verified}")
    print(f"Error: {result.error}")
    print(f"Steps: {result.steps_executed}")
    print(f"Data: {result.data}")

if __name__ == "__main__":
    main()
