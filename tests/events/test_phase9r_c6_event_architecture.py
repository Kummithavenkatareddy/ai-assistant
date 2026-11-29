"""Phase 9R-C6 EventBus, Telemetry, Projections, State Dimensions, and Transport Hardening Tests."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from contracts.events import EventCategory, EventEnvelope, RuntimeReadinessProjection, TaskActivityProjection
from contracts.task_state import CanonicalTaskState
from events.bus import (
    MAX_SUBSCRIBERS_PER_TOPIC,
    EventBus,
    event_bus_scope,
    get_event_bus,
    reset_event_bus,
)
from events.projections.agents import project_agents_panel_state
from events.projections.runtime import project_runtime_readiness
from events.projections.tasks import project_task_summary, project_tasks_snapshot
from events.state import (
    emit_event,
    get_runtime_dimensions,
    get_system_state,
    reset_runtime_state,
)
from events.telemetry import TelemetryCollector, get_telemetry_collector, redact_sensitive_fields, reset_telemetry_collector
from events.user_stream import emit_user_event
from persistence.task_state_store import TaskStateStore
from security.approval_manager import ApprovalManager
from server.ws import WebSocketConnectionManager


def test_event_bus_bounds_dedup_owner_cleanup_error_isolation_and_concurrency():
    """Canonical EventBus enforces subscriber caps, dedup, owner cleanup, error isolation, and seq ordering."""
    bus = EventBus(max_subscribers_per_topic=10)
    seen = []

    def bad_cb(ev, data):
        raise RuntimeError("boom")

    def good_cb(ev, data):
        seen.append((ev, data))

    sub_bad = bus.subscribe("TEST_EV", bad_cb, owner_id="owner_a")
    sub_good_1 = bus.subscribe("TEST_EV", good_cb, owner_id="owner_b")
    sub_good_dup = bus.subscribe("TEST_EV", good_cb, owner_id="owner_b")
    assert sub_good_1 == sub_good_dup
    assert bus.active_subscriber_count() == 2

    s1 = bus.publish("TEST_EV", {"n": 1})
    s2 = bus.publish("TEST_EV", {"n": 2})
    assert s2 > s1
    assert seen == [("TEST_EV", {"n": 1}), ("TEST_EV", {"n": 2})]
    stats = bus.get_stats()
    assert stats["subscriber_error_count"] == 2
    assert stats["delivered_count"] == 2
    assert stats["published_count"] == 2

    # Concurrent publishing stays thread-safe and monotonically sequenced
    with ThreadPoolExecutor(max_workers=4) as pool:
        seqs = list(pool.map(lambda idx: bus.publish("TEST_EV", {"n": idx}), range(20)))
    assert len(set(seqs)) == 20
    assert min(seqs) > s2

    # Subscriber cap enforced fail-closed
    for i in range(8):
        bus.subscribe("CAP_TOPIC", lambda _e, _d, i=i: None, owner_id="cap_owner")
    # Also note max_subscribers_per_topic is clamped to min 8 in EventBus
    for i in range(2):
        bus.subscribe("CAP_TOPIC", lambda _e, _d, i=i: None, owner_id="cap_owner")
    with pytest.raises(RuntimeError, match="subscriber cap"):
        bus.subscribe("CAP_TOPIC", lambda _e, _d: None, owner_id="cap_owner")

    assert bus.unsubscribe_owner("cap_owner") == 10
    assert bus.unsubscribe_by_id(sub_bad) is True
    assert bus.unsubscribe_by_id("missing") is False

    removed = bus.unsubscribe_all()
    assert removed == 1
    assert bus.is_shutdown is True
    assert bus.active_subscriber_count() == 0


def test_isolated_runtimes_and_event_bus_scope_prevent_cross_leakage(tmp_path):
    """Runtime A/B event buses and ContextVar event_bus_scope never leak events across runtimes."""
    rt_a = build_runtime(db_path=str(tmp_path / "a.db"), isolated=True)
    rt_b = build_runtime(db_path=str(tmp_path / "b.db"), isolated=True)
    try:
        recv_a = []
        recv_b = []
        rt_a.event_bus.subscribe("DEMO", lambda ev, d: recv_a.append(d), owner_id="a")
        rt_b.event_bus.subscribe("DEMO", lambda ev, d: recv_b.append(d), owner_id="b")

        with event_bus_scope(rt_a.event_bus):
            assert get_event_bus() is rt_a.event_bus
            emit_user_event("SAM_RESPONSE", "hello A", session_id="sess_a")
            get_event_bus().publish("DEMO", {"rt": "a"})

        assert recv_a == [{"rt": "a"}]
        assert recv_b == []

        shutdown(runtime=rt_a)
        assert rt_a.event_bus.is_shutdown is True
        assert rt_b.event_bus.is_shutdown is False
    finally:
        shutdown(runtime=rt_b)
        if not rt_a.is_shutdown:
            shutdown(runtime=rt_a)


def test_telemetry_bounds_and_sensitive_redaction():
    """TelemetryCollector enforces memory bounds and recursively redacts sensitive keys."""
    tc = TelemetryCollector(max_samples_per_metric=20, max_sessions=8)
    for idx in range(100):
        tc.record_duration_ms("plan_latency_ms", float(idx), session_id=f"s_{idx % 20}")
    tc.increment_counter("tasks_completed", 3, session_id="s_1")
    tc.record_recovery_outcome({
        "recovered": 1,
        "auth_token": "super_secret_token",
        "nested": {"api_key": "sk-1234", "prompt": "private user text"},
    })

    snap = tc.snapshot()
    assert snap["durations"]["plan_latency_ms"]["count"] == 20
    assert snap["tracked_sessions"] <= 8
    recovery = snap["last_recovery"]["summary"]
    assert recovery["recovered"] == 1
    assert recovery["auth_token"] == "[REDACTED]"
    assert recovery["nested"]["api_key"] == "[REDACTED]"
    assert recovery["nested"]["prompt"] == "[REDACTED]"

    redacted = redact_sensitive_fields({"password": "p1", "ok": "visible", "raw_audio": b"123"})
    assert redacted["password"] == "[REDACTED]"
    assert redacted["raw_audio"] == "[REDACTED]"
    assert redacted["ok"] == "visible"


def test_projections_and_independent_voice_vs_task_dimensions(tmp_path):
    """Projections are read-only and derive panel/task/readiness without touching core.agent_pool."""
    reset_runtime_state()
    db_file = str(tmp_path / "proj.db")
    store = TaskStateStore(db_path=db_file)
    store.save_canonical_task(
        CanonicalTaskState(
            task_id="t_active",
            session_id="sess_1",
            goal="Search weather",
            status="RUNNING",
            active_agent="executor",
            active_tool="web_search",
        )
    )

    # Voice/conversation transitions must NOT clobber active background task state in SQLite
    emit_event("LISTENING", {"source": "mic"})
    emit_event("INTERRUPTED", {"reason": "barge_in"})
    emit_event("RESPONDING", {"turn_id": "turn_1"})
    dims = get_runtime_dimensions()
    assert dims["voice_input_state"] == "LISTENING"
    assert dims["speech_playback_state"] == "INTERRUPTED"
    assert dims["conversation_state"] == "RESPONDING"

    task_row = store.get_canonical_task("t_active")
    assert task_row is not None
    assert task_row.status == "RUNNING"

    proj = project_task_summary(task_row)
    assert isinstance(proj, TaskActivityProjection)
    assert proj.activity_phase == "searching"
    assert proj.verification_state == "unknown"

    # Agents panel projection strictly uses scheduler.get_worker_statuses() + TaskStateStore
    fake_worker_busy = SimpleNamespace(
        worker_id="SchedulerWorker-0",
        is_busy=True,
        current_task_id="t_active",
        current_tool_name="web_search",
        started_at=123.0,
    )
    fake_worker_idle = SimpleNamespace(
        worker_id="SchedulerWorker-1",
        is_busy=False,
        current_task_id=None,
        current_tool_name=None,
        started_at=None,
    )
    fake_sched = SimpleNamespace(
        max_workers=2,
        is_shutdown=False,
        get_worker_statuses=lambda: [fake_worker_busy, fake_worker_idle],
        get_active_tasks=lambda: [],
    )
    panel = project_agents_panel_state(fake_sched, store)
    assert [w["agent_id"] for w in panel["actual_agent_pool"]] == ["SchedulerWorker-0", "SchedulerWorker-1"]
    assert panel["actual_agent_pool"][0]["state"] == "RUNNING"
    assert panel["actual_agent_pool"][1]["state"] == "IDLE"
    assert panel["scheduler_workers"][0]["worker_id"] == "SchedulerWorker-0"
    assert panel["max_active_agents"] == 2

    snap = project_tasks_snapshot(store)
    assert len(snap) == 1 and snap[0]["task_id"] == "t_active"

    fake_rt = SimpleNamespace(is_started=True, is_shutdown=False, scheduler=fake_sched, event_bus=EventBus())
    readiness = project_runtime_readiness(execution_ready=True, runtime=fake_rt, task_store=store)
    assert isinstance(readiness, RuntimeReadinessProjection)
    assert readiness.execution_ready is True
    assert readiness.voice_input_state == "LISTENING"
    assert readiness.speech_playback_state == "INTERRUPTED"
    assert readiness.active_tasks_count == 1
    assert readiness.degraded_reasons == []


def test_ws_manager_isolation_timeouts_dedup_no_db_write_and_reconnect_snapshot(tmp_path):
    """Verify WS transport never writes SQLite, drops slow clients safely, scopes sessions, and recovers snapshots."""
    reset_telemetry_collector()
    db_file = str(tmp_path / "ws_transport.db")
    store = TaskStateStore(db_path=db_file)
    TaskStateStore.set_instance(store)
    am = ApprovalManager(db_path=db_file, process_instance_id="proc_ws_test")
    with patch("persistence.task_state_store.TaskStateStore.get_instance", return_value=store):
        store.save_canonical_task(
            CanonicalTaskState(
                task_id="t_sess_a",
                session_id="sess_a",
                goal="Session A task",
                status="RUNNING",
            )
        )
        am.create_pending_approval(
            task_id="t_sess_a",
            session_id="sess_a",
            turn_id="turn_a",
            agent_identity="executor",
            tool_name="files.delete",
            operation="delete",
            canonical_resource_id="/tmp/x",
            arguments={"path": "/tmp/x"},
            human_preview_text="Delete /tmp/x",
        )

    async def _run_ws_checks():
        mgr = WebSocketConnectionManager()
        mgr._send_timeout_seconds = 0.05
        loop = asyncio.get_running_loop()
        mgr._loop = loop
        bus = EventBus()
        mgr._subscribed_bus = bus
        bus.subscribe("*", mgr._on_event_bus_event, owner_id="ws_manager")
        mgr._event_bus_subscribed = True

        def _make_mock_ws():
            ws = MagicMock()
            ws.client = SimpleNamespace(host="127.0.0.1")
            ws.accept = AsyncMock()
            ws.close = AsyncMock()
            ws.send_text = AsyncMock()
            ws.send_bytes = AsyncMock()
            return ws

        ws_a = _make_mock_ws()
        ws_b = _make_mock_ws()
        ws_slow = _make_mock_ws()

        async def _hang(_txt):
            await asyncio.sleep(0.3)

        ws_slow.send_text = AsyncMock(side_effect=_hang)

        with patch("server.ws.verify_ws_token", return_value=True), \
             patch("persistence.task_state_store.get_task_state_store", return_value=store), \
             patch("security.approval_manager.get_approval_manager", return_value=am):
            assert await mgr.connect(ws_a, token="t", session_id="sess_a") is True
            assert await mgr.connect(ws_b, token="t", session_id="sess_b") is True

            # Session A INITIAL_STATE includes Session A task & sanitized public approval (no internal lease/signature/raw args)
            init_a = ws_a.send_text.call_args[0][0]
            assert "t_sess_a" in init_a
            assert "lease_id" not in init_a
            assert "arguments_json" not in init_a
            # Session B INITIAL_STATE isolates Session A tasks/approvals
            init_b = ws_b.send_text.call_args[0][0]
            assert "t_sess_a" not in init_b

            ws_a.send_text.reset_mock()
            ws_b.send_text.reset_mock()

            # Register slow unscoped client
            mgr._active_connections.add(ws_slow)
            mgr._connection_locks[ws_slow] = asyncio.Lock()

            # Publish event scoped to sess_a with explicit event_id twice (dedup check)
            bus.publish("TASK_PROGRESS", {"event_id": "dup_1", "task_id": "t_sess_a", "session_id": "sess_a", "secret": "leak"})
            bus.publish("TASK_PROGRESS", {"event_id": "dup_1", "task_id": "t_sess_a", "session_id": "sess_a"})
            await asyncio.sleep(0.2)

            # Fast ws_a received exact 1 redacted event, slow client was dropped cleanly, ws_b isolated!
            assert ws_a.send_text.await_count == 1
            sent_payload = ws_a.send_text.call_args[0][0]
            assert "[REDACTED]" in sent_payload
            assert "leak" not in sent_payload
            assert ws_b.send_text.await_count == 0
            assert ws_slow not in mgr._active_connections

            snap_tel = get_telemetry_collector().snapshot()
            assert snap_tel["counters"].get("ws_slow_client_timeouts", 0) >= 1
            assert snap_tel["counters"].get("ws_duplicate_events_suppressed", 0) >= 1

            # Verify WS subscriber did NOT write TASK_PROGRESS into SQLite task_events table
            events_in_db = store.get_task_events("t_sess_a") if hasattr(store, "get_task_events") else []
            assert not any(e.get("event_type") == "TASK_PROGRESS" for e in events_in_db)

            # Verify CLIENT_READY builds INITIAL_SNAPSHOT including tasks & pending_approvals
            ws_a.send_text.reset_mock()
            await mgr.handle_client_message(ws_a, '{"type": "CLIENT_READY"}')
            init_snap_raw = ws_a.send_text.call_args[0][0]
            assert "INITIAL_SNAPSHOT" in init_snap_raw
            assert "t_sess_a" in init_snap_raw

            mgr.clear_subscriptions()
            assert bus.active_subscriber_count() == 0

    asyncio.run(_run_ws_checks())
