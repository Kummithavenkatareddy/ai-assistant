"""Phase V3-B Tests: Full Permission Lifecycle, Voice Approval Hardening, Coordinates & Passive Annotations."""

from __future__ import annotations

import os
import sys
import time

from contracts.dock import (
    AnnotationKind,
    AnnotationRegionBoundary,
    CoordinateSpace,
    DockPreferences,
    is_annotation_fresh,
    map_viewport_box_to_screen,
)
from interaction.pending.confirmation_manager import ConfirmationManager
from interaction.pending.pending_interaction import PendingInteractionManager
from interaction.routing.pending_resolver import PendingInteractionResolver
from security.approval_manager import ApprovalManager


def test_full_approval_to_single_attempt_claim_to_effect_verification(tmp_path):
    from persistence.task_state_store import TaskStateStore
    db_file = str(tmp_path / "lc.db")
    store = TaskStateStore(db_path=db_file)
    am = ApprovalManager(db_path=db_file, process_instance_id="proc_v3b")
    target_file = tmp_path / "approved_output.txt"
    args = {"path": str(target_file), "content": "authorized"}

    # 1. Create pending approval
    aid = am.create_pending_approval(
        task_id="t_lc", session_id="s_lc", turn_id="turn_1",
        agent_identity="ExecutionAgent", tool_name="file.write", operation="write",
        canonical_resource_id=str(target_file), arguments=args,
        human_preview_text="Write temporary verification file.",
        risk_level="CONFIRMATION_REQUIRED", ttl_seconds=60.0,
    )
    assert len(am.list_pending_approvals(session_id="s_lc")) == 1
    assert len(am.list_pending_approvals(session_id="s_other")) == 0  # session isolation!

    # 2. Explicit owner approval (one-time)
    ok_dec = am.record_human_decision(aid, approved=True, approved_by="owner_dock", decision="APPROVED", session_id="s_lc")
    assert ok_dec is True
    assert len(am.list_pending_approvals(session_id="s_lc")) == 0
    rec_app = am.get_approval(aid)
    digest = str(rec_app["canonical_arg_digest"])

    # 3. Real two-sided single-attempt claim succeeds ONCE for exact attempt/args/session!
    att1 = store.create_execution_attempt(
        task_id="t_lc", tool_name="file.write", operation="write",
        canonical_resource_id=str(target_file), canonical_arg_digest=digest,
        lease_id="lease_1", process_instance_id="proc_v3b",
    )
    am.claim_approval_for_attempt(attempt_id=att1, approval_id=aid, lease_id="lease_1")
    assert am.get_approval(aid)["status"] == "CLAIMED"

    # 4. Duplicate / concurrent second claim MUST RAISE (zero double execution!)
    att2 = store.create_execution_attempt(
        task_id="t_lc", tool_name="file.write", operation="write",
        canonical_resource_id=str(target_file), canonical_arg_digest=digest,
        lease_id="lease_2", process_instance_id="proc_v3b",
    )
    dup_blocked = False
    try:
        am.claim_approval_for_attempt(attempt_id=att2, approval_id=aid, lease_id="lease_2")
    except Exception:
        dup_blocked = True
    assert dup_blocked is True

    # 5. Execute authorized action and verify actual effect
    target_file.write_text(args["content"], encoding="utf-8")
    assert target_file.exists() and target_file.read_text(encoding="utf-8") == "authorized"

    # 6. Expired approval cannot be claimed
    aid_exp = am.create_pending_approval(
        task_id="t_lc", session_id="s_lc", turn_id="turn_2",
        agent_identity="ExecutionAgent", tool_name="file.write", operation="write",
        canonical_resource_id=str(target_file), arguments=args,
        human_preview_text="Expired test", ttl_seconds=-1.0,
    )
    am.expire_overdue_approvals()
    assert len(am.list_pending_approvals(session_id="s_lc")) == 0
    assert am.get_approval(aid_exp)["status"] == "EXPIRED"


def test_voice_approval_rejects_missing_conf_tts_echo_and_stale_revision():
    cm = ConfirmationManager()
    pm = PendingInteractionManager()
    resolver = PendingInteractionResolver(confirmation_manager=cm, pending_manager=pm)
    cm.register_confirmation(
        goal_id="g_v3b", action_name="file.move", parameters={"a": "b"},
        prompt_text="Move file?", session_id="s_v3b",
    )

    # Missing stt_confidence on VOICE must fail closed!
    d_miss = resolver.resolve("yes", session_id="s_v3b", metadata={"source": "VOICE"})
    assert d_miss is not None and d_miss.reason == "missing_stt_confidence_voice_approval_left_pending"

    # TTS echo blocked!
    d_echo = resolver.resolve("yes", session_id="s_v3b", metadata={"source": "TTS_ECHO"})
    assert d_echo is not None and d_echo.reason == "tts_echo_cannot_approve"

    d_echo2 = resolver.resolve("yes", session_id="s_v3b", metadata={"source": "VOICE", "stt_confidence": 0.99, "is_tts_echo": True})
    assert d_echo2 is not None and d_echo2.reason == "tts_echo_cannot_approve"

    # Stale expected_revision blocked!
    d_stale = resolver.resolve("yes", session_id="s_v3b", metadata={"source": "VOICE", "stt_confidence": 0.95, "expected_revision": 99})
    assert d_stale is not None and d_stale.reason == "stale_approval_revision"

    # Request must STILL be pending!
    assert cm.get_pending() is not None and not cm.get_pending().resolved


def test_coordinate_transform_and_annotation_freshness_provenance():
    # Negative secondary monitor + DPI 1.25 + zoom 1.0 + scroll y=120 (explicit DOCUMENT_CSS!)
    res = map_viewport_box_to_screen(
        (100, 200, 180, 44),
        window_rect=(-1920, 40, 0, 1080),
        chrome_top_offset_px=80,
        dpi_scale=1.25,
        zoom_factor=1.0,
        scroll_x=0,
        scroll_y=120,
        source_space=CoordinateSpace.DOCUMENT_CSS,
    )
    assert res == (-1920 + 125, 40 + 80 + 100, 225, 55)

    # Freshness / invalidation rules
    now = time.monotonic()
    ann = AnnotationRegionBoundary(
        region_id="r1", x=100, y=100, width=120, height=40,
        kind=AnnotationKind.TARGET_OUTLINE,
        task_id="t1", session_id="s1", window_hwnd=1234,
        observation_id="obs_1", safety_generation=5,
        created_monotonic=now, expires_monotonic=now + 5.0,
    )
    assert is_annotation_fresh(ann, now_monotonic=now + 1.0, active_task_id="t1", active_session_id="s1", active_hwnd=1234, active_safety_gen=5, active_observation_id="obs_1")[0] is True
    assert is_annotation_fresh(ann, now_monotonic=now + 6.0)[1] == "expired"
    assert is_annotation_fresh(ann, active_task_id="t_other")[1] == "task_mismatch"
    assert is_annotation_fresh(ann, active_session_id="s_other")[1] == "session_mismatch"
    assert is_annotation_fresh(ann, active_hwnd=9999)[1] == "window_changed"
    assert is_annotation_fresh(ann, active_safety_gen=6)[1] == "safety_generation_changed"
    assert is_annotation_fresh(ann, active_observation_id="obs_2")[1] == "observation_replaced"

    # Dock preferences round-trip new V3-B toggles
    p = DockPreferences.from_dict({"show_virtual_cursor": False, "show_target_highlights": True, "show_contextual_feedback": False})
    assert p.show_virtual_cursor is False and p.show_target_highlights is True and p.show_contextual_feedback is False


def test_passive_annotation_overlay_click_through_capture_excluded_and_clear():
    from PySide6 import QtWidgets
    from ui.annotation_overlay import PassiveAnnotationOverlay

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    ov = PassiveAnnotationOverlay()
    try:
        now = time.monotonic()
        good = AnnotationRegionBoundary(
            region_id="a1", x=120, y=120, width=200, height=56,
            kind=AnnotationKind.TARGET_OUTLINE, label="Destination",
            task_id="t1", session_id="s1", window_hwnd=100,
            observation_id="o1", safety_generation=2,
            created_monotonic=now, expires_monotonic=now + 10.0,
        )
        stale = AnnotationRegionBoundary(
            region_id="a2", x=120, y=200, width=200, height=56,
            kind=AnnotationKind.TARGET_OUTLINE,
            task_id="t1", session_id="s1", window_hwnd=100,
            observation_id="o_old", safety_generation=1,
            created_monotonic=now - 20.0, expires_monotonic=now - 5.0,
        )
        n = ov.set_annotations([good, stale], active_task_id="t1", active_session_id="s1", active_hwnd=100, active_safety_gen=2, active_observation_id="o1")
        app.processEvents()
        assert n == 1 and ov.active_count() == 1
        if sys.platform == "win32":
            assert ov.is_capture_excluded() is True
            assert ov._click_through_applied is True

        # Safety clear hides immediately!
        ov.clear_all("user_takeover")
        assert ov.active_count() == 0
        assert ov.isVisible() is False
    finally:
        ov.close()
