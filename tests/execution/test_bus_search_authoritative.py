"""
Authoritative Bus Search & Verification Tests.
tests/execution/test_bus_search_authoritative.py

Verifies:
1. Fake search_buses mock data is completely removed.
2. TOOL_SUCCESS != MILESTONE_VERIFIED != GOAL_VERIFIED.
3. BrowserSearchBusesTool delegates to BrowserTaskManager.
4. Requires browser evidence (URL, DOM extracted records) for GOAL_VERIFIED.
5. In the absence of extracted records, does NOT say 'Found four buses' or claim success.
"""

import pytest
from unittest.mock import MagicMock, patch
from contracts.action_result import ActionResult, VerificationStatus
from capabilities.browser.tools import BrowserSearchBusesTool
from capabilities.browser.verification import BrowserVerifier
from capabilities.browser.task_manager import BrowserTaskManager
from contracts.browser import BrowserTaskResult, BrowserTaskStateEnum


def test_no_hardcoded_fake_four_buses():
    """Verify the hardcoded APSRTC / KSRTC mock list has been removed."""
    tool = BrowserSearchBusesTool()

    # When BrowserTaskManager returns unverified / failure
    mock_res = BrowserTaskResult(
        summary="No buses found",
        data={"buses": []},
        verified=False,
        error="NoBusRecordsFound",
    )

    with patch.object(BrowserTaskManager, "create_task") as mock_create, \
         patch.object(BrowserTaskManager, "execute_task_loop", return_value=mock_res):
        res = tool.execute({"origin": "Nellore", "destination": "Bangalore", "date": "2026-10-10"})

    # Must be failure and NOT return 4 mock buses
    assert res.success is False
    assert res.verified is False
    assert res.verification_status == VerificationStatus.FAILED.value
    assert "APSRTC" not in (res.message or "")
    assert "Found 4 matching bus services" not in (res.message or "")
    assert res.data.get("buses") == []


def test_tool_success_does_not_equal_goal_verified_without_evidence():
    """
    Enforce TOOL_SUCCESS != MILESTONE_VERIFIED != GOAL_VERIFIED.
    A tool returning success=True without extracted records cannot be verified.
    """
    verifier = BrowserVerifier()
    res = ActionResult.execution_success(
        action="browser.search_buses",
        message="Search submitted",
        data={"origin": "Nellore", "destination": "Bangalore"},  # Missing 'buses' records and 'url'
        verified=True,
    )

    verified_res = verifier.verify(res)
    assert verified_res.verified is False
    assert verified_res.verification_status == VerificationStatus.FAILED.value


def test_goal_verified_with_browser_evidence():
    """
    When real bus records are extracted from DOM with URL evidence,
    BrowserVerifier marks VERIFIED.
    """
    verifier = BrowserVerifier()
    real_buses = [
        {"operator": "Real Operator A", "fare": "₹600", "departure": "21:00"}
    ]
    res = ActionResult.execution_success(
        action="browser.search_buses",
        message="Found 1 bus",
        data={
            "origin": "Nellore",
            "destination": "Bangalore",
            "buses": real_buses,
            "url": "https://www.abhibus.com/bus_search/Nellore/Bangalore/2026-10-10",
        },
        verified=True,
    )

    verified_res = verifier.verify(res)
    assert verified_res.verified is True
    assert verified_res.verification_status == VerificationStatus.VERIFIED.value
    assert verified_res.verification_details["has_results"] is True
    assert verified_res.verification_details["result_count"] == 1


def test_search_buses_delegates_to_browser_task_manager():
    """Verify BrowserSearchBusesTool delegates structured goal to BrowserTaskManager."""
    tool = BrowserSearchBusesTool()

    created_tasks = []

    def fake_create_task(goal, variables=None, milestones=None, **kwargs):
        created_tasks.append({"goal": goal, "variables": variables, "milestones": milestones})
        ctx = MagicMock()
        ctx.task_id = "test_task_123"
        return ctx

    mock_res = BrowserTaskResult(
        summary="Search verified",
        data={"buses": [{"operator": "VRL Travels", "fare": "₹900"}]},
        url="https://www.abhibus.com/bus_search",
        title="Bus Search Results",
        verified=True,
    )

    with patch.object(BrowserTaskManager, "create_task", side_effect=fake_create_task), \
         patch.object(BrowserTaskManager, "execute_task_loop", return_value=mock_res):
        res = tool.execute({
            "origin": "Nellore",
            "destination": "Bangalore",
            "date": "10 October 2026",
            "site": "abhibus",
        })

    assert len(created_tasks) == 1
    t = created_tasks[0]
    assert t["variables"]["domain"] == "browser"
    assert t["variables"]["goal"] == "search_bus"
    assert t["variables"]["site"] == "abhibus"
    assert t["variables"]["origin"] == "Nellore"
    assert t["variables"]["destination"] == "Bangalore"
    assert t["variables"]["date"] == "2026-10-10"

    assert res.success is True
    assert res.verified is True
    assert res.data["service_count"] == 1
    assert res.data["buses"][0]["operator"] == "VRL Travels"
