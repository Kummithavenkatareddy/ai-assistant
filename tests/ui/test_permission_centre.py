"""Phase V3-A.1 Tests: Permission Centre UI, Unified Projection, Backend Guards & Voice Approval Reliability."""

from __future__ import annotations

import sys
from unittest.mock import MagicMock

from contracts.dock import (
    PendingRequestCategory,
    build_safe_pending_request_item,
    merge_pending_request_snapshots,
)
from contracts.decision_routing import InteractionType
from interaction.pending.confirmation_manager import ConfirmationManager
from interaction.pending.pending_interaction import PendingInteraction, PendingInteractionManager
from interaction.routing.pending_resolver import PendingInteractionResolver
from security.safety_controller import SafetyController, get_safety_controller, set_safety_controller


def test_pending_request_contract_sanitizes_and_prevents_approve_all_and_stale_resurrection():
    it = build_safe_pending_request_item(
        request_id="req_1",
        request_type=PendingRequestCategory.ACTION_APPROVAL,
        source_store="approval_manager",
        task_id="t1",
        task_label="Send API token secret123",
        description="Use Bearer abcdefghij",
        resolution_options=("Deny", "Approve All", "Approve once"),
        state_revision=2,
    )
    assert it.task_label == "Protected interaction"
    assert it.description == "Protected interaction"
    assert "Approve All" not in it.resolution_options
    assert list(it.resolution_options) == ["Deny", "Approve once"]

    # Out-of-order stale revision ignored & resolved ID never resurrected
    merged = merge_pending_request_snapshots(
        existing=[{"request_id": "r1", "state_revision": 3, "status": "PENDING"}],
        incoming=[
            {"request_id": "r1", "state_revision": 2, "status": "PENDING"},
            {"request_id": "r2", "state_revision": 1, "status": "PENDING"},
        ],
        resolved_ids=["r2"],
    )
    assert merged == []


def test_voice_approval_blocks_ambiguous_low_conf_and_untrusted_sources(tmp_path):
    cm = ConfirmationManager()
    pm = PendingInteractionManager()
    resolver = PendingInteractionResolver(confirmation_manager=cm, pending_manager=pm)

    # Register one confirmation + one separate pending interaction (2 unresolved across stores!)
    cm.register_confirmation(
        goal_id="g_conf",
        action_name="file.move",
        parameters={"src": "a", "dst": "b"},
        prompt_text="Move file a to b?",
        session_id="sess_v",
    )
    pm.register(PendingInteraction(
        interaction_id="pi_other", goal_id="g_other", task_id="t_other",
        session_id="sess_v", workflow_type="browser", question_type="AUTH_REQUIRED",
        question="Sign in required", waiting_for="human_verification",
    ))

    # 1. Low STT confidence leaves pending
    d_low = resolver.resolve("yes", session_id="sess_v", metadata={"source": "VOICE", "stt_confidence": 0.45})
    assert d_low is not None and d_low.reason == "low_confidence_voice_approval_left_pending"
    assert cm.get_pending() is not None and not cm.get_pending().resolved

    # 2. Untrusted webpage text cannot approve
    d_web = resolver.resolve("yes", session_id="sess_v", metadata={"source": "WEB_CONTENT"})
    assert d_web is not None and d_web.reason == "untrusted_source_cannot_approve"
    assert cm.get_pending() is not None and not cm.get_pending().resolved

    # 3. Ambiguous "yes" with 2 pending requests leaves BOTH pending!
    d_amb = resolver.resolve("yes", session_id="sess_v", metadata={"source": "VOICE", "stt_confidence": 0.96})
    assert d_amb is not None and d_amb.reason == "ambiguous_multiple_pending_requests"
    assert d_amb.metadata["pending_count"] == 2
    assert cm.get_pending() is not None and not cm.get_pending().resolved

    # 4. Resolve the other interaction so ONLY 1 request remains -> eligible unambiguous "yes" succeeds!
    pm.resolve(goal_id="g_other", session_id="sess_v", user_response="Cancel")
    d_ok = resolver.resolve("yes", session_id="sess_v", metadata={"source": "VOICE", "stt_confidence": 0.96})
    assert d_ok is not None and d_ok.reason == "answers_active_pending_confirmation"
    assert d_ok.metadata["confirmation_resolved"] == "CONFIRMED"


def test_permission_centre_ui_cards_no_optimistic_remove_and_estop():
    from PySide6 import QtWidgets
    from ui.floating_dock import FloatingDockWindow

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    client = MagicMock()
    win = FloatingDockWindow(client=client)
    try:
        win.show()
        app.processEvents()

        # Empty state initially
        assert win.perm_badge.isVisible() is False
        assert win.perm_btn.toolTip() == "No pending requests"
        assert win.perm_panel.isVisible() is False

        items = [
            {
                "request_id": "p1", "request_type": "permission_request", "source_store": "pending_interaction_manager",
                "task_id": "t1", "session_id": "s1", "task_label": "Research documentation",
                "description": "Allow SAM to observe the active Chrome window for this task.",
                "permission_scope": "Current window · Current task", "resolution_options": ["Deny", "Allow once"],
                "status": "PENDING", "state_revision": 1,
            },
            {
                "request_id": "a1", "request_type": "action_approval", "source_store": "approval_manager",
                "task_id": "t2", "session_id": "s1", "task_label": "Organize documents",
                "description": "Move 5 selected documents into the Reports folder.",
                "permission_scope": "Specified files only", "resolution_options": ["Deny", "Approve once"],
                "status": "PENDING", "state_revision": 1,
            },
            {
                "request_id": "h1", "request_type": "human_intervention", "source_store": "pending_interaction_manager",
                "task_id": "t3", "session_id": "s1", "task_label": "Search accommodation",
                "description": "Complete the website sign-in manually before continuing.",
                "permission_scope": "Observation suspended", "observation_suspended": True,
                "resolution_options": ["Cancel task", "Completed & Resume"],
                "status": "WAITING_FOR_USER", "state_revision": 1,
            },
        ]
        # Arrival updates badge count WITHOUT auto-expanding panel!
        win.set_pending_requests(items, emergency_stopped=False)
        assert win.perm_badge.isVisible() is True
        assert win.perm_badge.text() == "3"
        assert win.perm_btn.toolTip() == "3 pending requests"
        assert win.perm_panel.isVisible() is False

        # Open panel -> closing never resolves/dismisses requests!
        win.set_permission_centre_open(True)
        assert win.perm_panel.isVisible() is True
        if sys.platform == "win32":
            assert win.is_capture_excluded() is True
        win.set_permission_centre_open(False)
        assert len(win._pending_items) == 3

        # Failed backend resolution keeps request visible (NO optimistic removal!)
        win.set_permission_centre_open(True)
        client.post_json.return_value = {"success": False, "error_code": "SESSION_ID_MISMATCH", "message": "Session mismatch"}
        win._on_pending_card_action(items[0], "Allow once")
        assert len(win._pending_items) == 3
        assert win.perm_err_lbl.isVisible() is True

        # Successful resolution removes only that exact request!
        client.post_json.return_value = {"success": True, "request_id": "p1"}
        win._on_pending_card_action(items[0], "Allow once")
        assert len(win._pending_items) == 2
        assert win.perm_badge.text() == "2"

        # Emergency stop banner displays cleanly
        win.set_pending_requests(win._pending_items, emergency_stopped=True)
        assert win.perm_estop_banner.isVisible() is True
    finally:
        win.close()


def test_backend_dock_pending_requests_resolve_guards(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import server.router as router_mod
    from server.auth import verify_token

    app = FastAPI()
    app.include_router(router_mod.router)
    app.dependency_overrides[verify_token] = lambda: "test_token"
    tc = TestClient(app)

    prev_sc = get_safety_controller()
    sc = SafetyController(isolated=True)
    set_safety_controller(sc)
    try:
        # Reject Approve All!
        r_all = tc.post("/api/dock/pending-requests/resolve", json={
            "request_id": "x", "source_store": "approval_manager", "decision": "Approve All",
        })
        assert r_all.status_code == 400

        # Reject non-cancel while Emergency Stop latched!
        sc.trigger_emergency_stop(source="v3a1_test", reason="test")
        r_es = tc.post("/api/dock/pending-requests/resolve", json={
            "request_id": "x", "source_store": "approval_manager", "decision": "Approve once",
        })
        assert r_es.status_code == 200 and r_es.json()["error_code"] == "EMERGENCY_STOP_LATCHED"
    finally:
        set_safety_controller(prev_sc)
