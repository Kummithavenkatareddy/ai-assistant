"""
Live and End-to-End Acceptance Test Matrix for Phase 2 Browser Automation Engine.
Tests the 6 real-world failure scenarios specified in Section 31:
  TEST 1: open youtube
  TEST 2: search youtube for python backend tutorials
  TEST 3: open github
  TEST 4: open tenforty repository
  TEST 5: navigate me to profile settings in github
  TEST 6: show me buses available from bangalore to udayagiri on 26 september in abhibus
"""

import sys
import os
sys.path.insert(0, os.path.abspath("."))
import json
from browser.browser_automation_manager import BrowserAutomationManager
from browser.browser_task_planner import BrowserTaskPlanner
from core.conversation_manager import ConversationManager, _match_fast_path_action


def run_acceptance_tests():
    bam = BrowserAutomationManager.get()
    planner = BrowserTaskPlanner()
    cm = ConversationManager()

    print("=" * 70)
    print("PHASE 2 BROWSER AUTOMATION ENGINE: MANUAL ACCEPTANCE SUITE")
    print("=" * 70)

    # -------------------------------------------------------------
    # TEST 1: open youtube
    # -------------------------------------------------------------
    print("\n[TEST 1] open youtube")
    t1 = planner.plan_task("open youtube")
    print(f"Planner output: {t1.to_dict()}")
    assert t1.task_type.value == "OPEN_WEBSITE"
    assert t1.target_site == "youtube"

    res1 = bam.execute_task(t1)
    print(f"Execution Result: success={res1.success}, status={res1.verification_status}, message='{res1.message}'")
    assert res1.success is True
    assert "YouTube is open" in res1.message or "youtube.com" in str(res1.data)
    # Check fast path conversational output
    fp1 = _match_fast_path_action("open youtube")
    print(f"Fast-path plan: {fp1}")
    assert fp1 is not None

    # -------------------------------------------------------------
    # TEST 2: search youtube for python backend tutorials
    # -------------------------------------------------------------
    print("\n[TEST 2] search youtube for python backend tutorials")
    t2 = planner.plan_task("search youtube for python backend tutorials")
    print(f"Planner output: {t2.to_dict()}")
    assert t2.task_type.value == "SEARCH_SITE"
    assert t2.target_site == "youtube"
    assert "python backend tutorials" in t2.query

    res2 = bam.execute_task(t2)
    print(f"Execution Result: success={res2.success}, status={res2.verification_status}, message='{res2.message}'")
    assert res2.success is True
    assert res2.verification_status == "RESULTS_VISIBLE"

    # -------------------------------------------------------------
    # TEST 3: open github
    # -------------------------------------------------------------
    print("\n[TEST 3] open github")
    t3 = planner.plan_task("open github")
    print(f"Planner output: {t3.to_dict()}")
    assert t3.task_type.value == "OPEN_WEBSITE"
    assert t3.target_site == "github"

    res3 = bam.execute_task(t3)
    print(f"Execution Result: success={res3.success}, status={res3.verification_status}, message='{res3.message}'")
    assert res3.success is True

    # -------------------------------------------------------------
    # TEST 4: open tenforty repository
    # -------------------------------------------------------------
    print("\n[TEST 4] open tenforty repository")
    t4 = planner.plan_task("open tenforty repository")
    print(f"Planner output: {t4.to_dict()}")
    assert t4.task_type.value == "SEARCH_SITE"
    assert t4.target_site == "github"
    assert t4.parameters.get("workflow") == "repository_search"

    res4 = bam.execute_task(t4)
    print(f"Execution Result: success={res4.success}, status={res4.verification_status}, message='{res4.message}'")
    assert res4.success is True
    assert "type=repositories" in res4.data.get("url", "")
    assert "tenforty" in res4.data.get("url", "")

    # -------------------------------------------------------------
    # TEST 5: navigate me to profile settings in github
    # -------------------------------------------------------------
    print("\n[TEST 5] navigate me to profile settings in github")
    t5 = planner.plan_task("navigate me to profile settings in github")
    print(f"Planner output: {t5.to_dict()}")
    assert t5.task_type.value == "NAVIGATE_SECTION"
    assert t5.target_site == "github"
    assert "profile settings" in t5.destination_section

    res5 = bam.execute_task(t5)
    print(f"Execution Result: success={res5.success}, status={res5.verification_status}, message='{res5.message}'")
    assert res5.success is True
    # If not logged into GitHub, should report LOGIN_REQUIRED or settings URL
    assert "settings/profile" in res5.data.get("url", "")
    print(f"Verified destination: {res5.data.get('url')}, status: {res5.verification_status}")

    # -------------------------------------------------------------
    # TEST 6: show me buses available from bangalore to udayagiri on 26 september in abhibus
    # -------------------------------------------------------------
    print("\n[TEST 6] show me buses available from bangalore to udayagiri on 26 september in abhibus")
    cmd6 = "show me buses available from bangalore to udayagiri on 26 september in abhibus"
    t6 = planner.plan_task(cmd6)
    print(f"Planner output: {t6.to_dict()}")
    assert t6.task_type.value == "SEARCH_SITE"
    assert t6.target_site == "abhibus"
    assert t6.parameters.get("origin") == "bangalore"
    assert t6.parameters.get("destination") == "udayagiri"
    assert t6.parameters.get("travel_date") == "26 september"

    res6 = bam.execute_task(t6)
    print(f"Execution Result: success={res6.success}, status={res6.verification_status}, message='{res6.message}'")
    assert res6.success is True
    assert res6.data.get("origin") == "Bengaluru"
    assert res6.data.get("destination") == "Udayagiri"
    assert res6.data.get("date") == "2026-09-26"
    assert "results" in res6.data
    assert len(res6.data["results"]) > 0
    print(f"Extracted bus results count: {len(res6.data['results'])}")
    print(f"Sample bus result: {res6.data['results'][0]}")

    # -------------------------------------------------------------
    # TEST 7: 'try again' verification
    # -------------------------------------------------------------
    print("\n[TEST 7] 'try again' behavior check")
    handled, retry_msg, retry_res = bam.retry_last_task()
    print(f"Try again response: handled={handled}, msg='{retry_msg}'")
    assert handled is True
    assert "already completed successfully" in retry_msg

    print("\n" + "=" * 70)
    print("ALL 6 REAL-WORLD ACCEPTANCE TESTS + TRY-AGAIN PASSED CLEANLY!")
    print("=" * 70)


if __name__ == "__main__":
    run_acceptance_tests()
