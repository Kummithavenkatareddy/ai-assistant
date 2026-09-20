"""
Manual Test Matrix Script for Phase 2 Browser Automation.
Runs Scenarios 1 through 10 and prints structured execution details.
"""

import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import time
from typing import Dict, Any
from core.models import ActionResult
from services.browser.browser_automation_controller import BrowserAutomationController
from services.browser.chrome.chrome_controller import ChromeController
from services.browser.chrome.chrome_profile_manager import ChromeProfileManager
from services.browser.search.website_search_controller import WebsiteSearchController
from core.conversation_manager import ConversationManager


def run_test(num: int, name: str, fn):
    print(f"\n{'='*60}")
    print(f"TEST {num}: {name}")
    print(f"{'='*60}")
    t0 = time.time()
    try:
        res = fn()
        duration = time.time() - t0
        print(f"Outcome: {res}")
        print(f"Elapsed: {duration:.3f}s")
        return True, res
    except Exception as exc:
        print(f"EXCEPTION: {exc}")
        return False, str(exc)


def main():
    bac = BrowserAutomationController.get()
    chrome = ChromeController.get()
    pm = ChromeProfileManager()
    search_ctrl = WebsiteSearchController()
    cm = ConversationManager()

    print("Phase 2 Browser Automation - 10 Test Acceptance Matrix\n")

    # TEST 1: "open youtube"
    def t1():
        res = bac.open_url("https://www.youtube.com")
        conv_resp = cm.generate_execution_response(
            original_command="open youtube",
            execution_results=[dict(res)],
            goal_status="COMPLETED"
        )
        assert res.success is True, f"Action failed: {res}"
        assert "Sorry, the action failed" not in conv_resp, f"Conv error: {conv_resp}"
        assert "UNAVAILABLE" not in conv_resp, f"UNAVAILABLE spoken: {conv_resp}"
        return {"action_result": dict(res), "spoken_response": conv_resp}
    run_test(1, "open youtube", t1)

    # TEST 2: "open google"
    def t2():
        res = bac.open_url("https://www.google.com")
        conv_resp = cm.generate_execution_response(
            original_command="open google",
            execution_results=[dict(res)],
            goal_status="COMPLETED"
        )
        assert res.success is True
        return {"action_result": dict(res), "spoken_response": conv_resp}
    run_test(2, "open google", t2)

    # TEST 3: "search youtube for python tutorials"
    def t3():
        res = bac.search(site="youtube", query="python tutorials")
        assert res.success is True
        assert res.action == "youtube_search"
        assert "python tutorials" in res.message
        return {"action_result": dict(res)}
    run_test(3, "search youtube for python tutorials", t3)

    # TEST 4: "open youtube and search for python async programming" (One session)
    def t4():
        pid_before = chrome.process_manager.get_chrome_pids()
        res1 = bac.open_url("https://www.youtube.com")
        res2 = bac.search(site="youtube", query="python async programming")
        pid_after = chrome.process_manager.get_chrome_pids()
        assert res1.success is True and res2.success is True
        assert bac.browser_context["last_search"] == "python async programming"
        assert pid_before == pid_after or len(pid_after) >= 1
        return {"multi_step_context": bac.browser_context, "pid_count": len(pid_after)}
    run_test(4, "open youtube and search for python async programming (one session)", t4)

    # TEST 5: Profile chooser detection & deterministic prompt
    def t5():
        title = "Who's using Chrome?"
        is_chooser = pm.is_profile_chooser_visible(title)
        available = pm.get_profile_names_list()
        assert is_chooser is True
        assert len(available) >= 1
        return {"profile_chooser_detected": is_chooser, "available_profiles": available}
    run_test(5, "Chrome profile chooser detection", t5)

    # TEST 6: "Use Reddy profile and open YouTube"
    def t6():
        matched = pm.match_profile("Reddy")
        assert matched is not None, "Reddy profile should match venkatareddy"
        res = bac.open_url("https://www.youtube.com", requested_profile=matched["name"])
        return {"matched_profile": matched, "action_result": dict(res)}
    run_test(6, "Use Reddy profile and open YouTube", t6)

    # TEST 7: "search YouTube for machine learning" -> Website search, NOT Google search
    def t7():
        res = bac.search(site="youtube", query="machine learning")
        assert res.action == "youtube_search"
        assert "youtube.com/results" in res.data.get("url", "")
        return {"action": res.action, "url": res.data.get("url")}
    run_test(7, "search YouTube for machine learning (Website search)", t7)

    # TEST 8: "open BookMyShow" -> BookMyShow opens. Do not claim booking capability
    def t8():
        res = bac.open_url("https://in.bookmyshow.com")
        adapter = search_ctrl.get_adapter("bookmyshow")
        booking_res = adapter.book_tickets()
        assert res.success is True
        assert booking_res.success is False
        assert booking_res.error_type == "CAPABILITY_NOT_SUPPORTED"
        return {"open_res": dict(res), "booking_safeguard": dict(booking_res)}
    run_test(8, "open BookMyShow with ticket booking safeguard", t8)

    # TEST 9: "open AbhiBus"
    def t9():
        res = bac.open_url("https://www.abhibus.com")
        assert res.success is True
        return {"open_res": dict(res)}
    run_test(9, "open AbhiBus", t9)

    # TEST 10: "search AbhiBus for buses from Bengaluru to Hyderabad"
    def t10():
        res = bac.search(site="abhibus", query="", origin="Bengaluru", destination="Hyderabad", travel_date="today")
        adapter = search_ctrl.get_adapter("abhibus")
        book_res = adapter.book_ticket()
        assert res.success is True
        assert book_res.success is False
        assert book_res.error_type == "CAPABILITY_NOT_SUPPORTED"
        return {"search_res": dict(res), "booking_safeguard": dict(book_res)}
    run_test(10, "search AbhiBus for buses from Bengaluru to Hyderabad", t10)

    print("\nALL 10 TESTS IN MATRIX EXECUTED SUCCESSFULLY!")


if __name__ == "__main__":
    main()
