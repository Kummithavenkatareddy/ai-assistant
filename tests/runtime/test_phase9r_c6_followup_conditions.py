"""Phase 9R-C6 verification tests for all Phase 9R-C5 follow-up conditions."""

from __future__ import annotations

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from agents._concurrency import BoundedAgentCallRunner
from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from contracts.action_result import ActionResult
from contracts.agents.execution import StepExecutionRequest
from contracts.schemas import PermissionLevel, ToolParameter, ToolSchema
from execution.tools.base import BaseTool
from execution.tools.registry import build_tool_defaults_resolver
from persistence.migrations.runner import SchemaMigrationError
from persistence.migrations.v003_memory_schema import (
    _LAYERED_MEMORY_STATEMENTS,
    ensure_layered_memory_schema,
)
from security.approval_manager import ApprovalManager, SecurityViolationError, canonicalize_arguments, compute_payload_sha256
from security.capability import CapabilitySigner, InvalidExecutionCapabilityError, MissingExecutionCapabilityError


def _make_schema(name: str, default_mode: str = "safe") -> ToolSchema:
    return ToolSchema(
        name=name,
        description="test tool",
        parameters={
            "target": ToolParameter(name="target", type_name="string", required=True),
            "mode": ToolParameter(name="mode", type_name="string", required=False, default=default_mode),
        },
    )


def test_basetool_subclasses_direct_indirect_dual_override_and_concurrency_barrier():
    """Verify BaseTool template enforcement across direct, indirect, dual, and concurrent invocations."""
    signer = CapabilitySigner(process_instance_id="proc_9rc6_followups")
    side_effects = []

    class LegacyExecuteOnlyTool(BaseTool):
        def __init__(self):
            super().__init__(
                name="demo.legacy_exec",
                description="legacy style",
                input_schema=_make_schema("demo.legacy_exec"),
                permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
            )
            self.signer = signer

        def execute(self, params, context=None, cancellation_token=None, **kwargs):
            side_effects.append(("legacy", dict(params)))
            return ActionResult.execution_success(action=self.name, data={"ok": True})

    class MidTool(BaseTool):
        def _do_execute(self, params, context=None, cancellation_token=None):
            side_effects.append(("mid", dict(params)))
            return ActionResult.execution_success(action=self.name, data={"ok": True})

    class IndirectLeafTool(MidTool):
        def __init__(self):
            super().__init__(
                name="demo.indirect",
                description="indirect",
                input_schema=_make_schema("demo.indirect"),
                permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
            )
            self.signer = signer

    class CapAwareTool(BaseTool):
        def __init__(self):
            super().__init__(
                name="demo.cap_aware",
                description="cap aware",
                input_schema=_make_schema("demo.cap_aware"),
                permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
            )
            self.signer = signer

        def _do_execute(self, params, context=None, cancellation_token=None, capability=None, operation="cap_aware", **_kw):
            side_effects.append(("cap_aware", dict(params), capability.capability_id))
            return ActionResult.execution_success(action=self.name, data={"ok": True})

    # Dual override must fail closed at class definition time
    with pytest.raises(TypeError, match="cannot override both"):
        class _BadDualTool(BaseTool):  # noqa: F841
            def execute(self, params, context=None, cancellation_token=None):
                return ActionResult.execution_success(action="bad")

            def _do_execute(self, params, context=None, cancellation_token=None):
                return ActionResult.execution_success(action="bad")

    legacy_tool = LegacyExecuteOnlyTool()
    leaf_tool = IndirectLeafTool()
    cap_tool = CapAwareTool()

    with pytest.raises(MissingExecutionCapabilityError):
        legacy_tool.execute({"target": "alice"})
    with pytest.raises(MissingExecutionCapabilityError):
        leaf_tool.execute({"target": "alice"})
    with pytest.raises(SecurityViolationError):
        legacy_tool.execute({"target": "alice", "confirmed": True})

    # Concurrent barrier with same single-use capability (standard _do_execute)
    clean_params = {"target": "alice"}
    arg_digest = compute_payload_sha256(canonicalize_arguments(clean_params))
    cap1 = signer.sign_capability(
        task_id="t1",
        attempt_id="a1",
        approval_id="apr1",
        tool_name=leaf_tool.name,
        operation="indirect",
        canonical_resource_id="res1",
        canonical_arg_digest=arg_digest,
    )
    barrier1 = threading.Barrier(2)
    results1 = []

    def _race_leaf():
        barrier1.wait(timeout=2.0)
        try:
            results1.append(("ok", leaf_tool.execute(dict(clean_params), capability=cap1)))
        except Exception as exc:
            results1.append(("err", type(exc).__name__))

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_race_leaf)
        f2 = pool.submit(_race_leaf)
        f1.result(timeout=5.0)
        f2.result(timeout=5.0)

    assert sorted(r[0] for r in results1) == ["err", "ok"]
    assert len([s for s in side_effects if s[0] == "mid"]) == 1

    # Concurrent barrier for capability-aware subclass (reservation + finally consumption)
    cap2 = signer.sign_capability(
        task_id="t2",
        attempt_id="a2",
        approval_id="apr2",
        tool_name=cap_tool.name,
        operation="cap_aware",
        canonical_resource_id="res2",
        canonical_arg_digest=arg_digest,
    )
    barrier2 = threading.Barrier(2)
    results2 = []

    def _race_cap_aware():
        barrier2.wait(timeout=2.0)
        try:
            results2.append(("ok", cap_tool.execute(dict(clean_params), capability=cap2, attempt_id="a2", operation="cap_aware")))
        except Exception as exc:
            results2.append(("err", type(exc)))

    with ThreadPoolExecutor(max_workers=2) as pool:
        g1 = pool.submit(_race_cap_aware)
        g2 = pool.submit(_race_cap_aware)
        g1.result(timeout=5.0)
        g2.result(timeout=5.0)

    assert sorted(r[0] for r in results2) == ["err", "ok"]
    err_entry = [r for r in results2 if r[0] == "err"][0]
    assert issubclass(err_entry[1], InvalidExecutionCapabilityError)
    assert len([s for s in side_effects if s[0] == "cap_aware"]) == 1


def test_isolated_runtimes_preserve_distinct_tool_defaults_resolvers(tmp_path):
    """Conflicting schema defaults across isolated Runtime A & Runtime B do not overwrite Runtime A."""
    rt_a = build_runtime(db_path=str(tmp_path / "rt_a.db"), isolated=True)
    rt_b = build_runtime(db_path=str(tmp_path / "rt_b.db"), isolated=True)
    try:
        class _ToolA(BaseTool):
            def __init__(self):
                super().__init__(
                    name="custom.shared_op",
                    description="tool a",
                    input_schema=_make_schema("custom.shared_op", default_mode="alpha_default"),
                    permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
                )

            def _do_execute(self, params, context=None, cancellation_token=None):
                return ActionResult.execution_success(action=self.name)

        class _ToolB(BaseTool):
            def __init__(self):
                super().__init__(
                    name="custom.shared_op",
                    description="tool b",
                    input_schema=_make_schema("custom.shared_op", default_mode="beta_default"),
                    permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
                )

            def _do_execute(self, params, context=None, cancellation_token=None):
                return ActionResult.execution_success(action=self.name)

        rt_a.tool_registry.register(_ToolA())
        rt_b.tool_registry.register(_ToolB())
        assert rt_a.approval_manager._tool_defaults_resolver("custom.shared_op") == {"mode": "alpha_default"}
        assert rt_b.approval_manager._tool_defaults_resolver("custom.shared_op") == {"mode": "beta_default"}

        appr_a_id = rt_a.approval_manager.create_pending_approval(
            task_id="task_a",
            session_id="sess_a",
            turn_id="turn_a",
            agent_identity="executor",
            tool_name="custom.shared_op",
            operation="shared_op",
            canonical_resource_id="res_a",
            arguments={"target": "alice", "mode": "alpha_default"},
            human_preview_text="Run custom op for alice",
        )
        appr_b_id = rt_b.approval_manager.create_pending_approval(
            task_id="task_b",
            session_id="sess_b",
            turn_id="turn_b",
            agent_identity="executor",
            tool_name="custom.shared_op",
            operation="shared_op",
            canonical_resource_id="res_b",
            arguments={"target": "alice", "mode": "beta_default"},
            human_preview_text="Run custom op for alice",
        )
        # Omitting optional "mode" during UI confirmation must resolve via each runtime's own defaults resolver
        res_a = rt_a.approval_manager.record_human_decision(
            approval_id=appr_a_id,
            approved=True,
            approved_by="user_a",
            approval_method="UI_BUTTON",
            approved_arguments={"target": "alice"},
        )
        res_b = rt_b.approval_manager.record_human_decision(
            approval_id=appr_b_id,
            approved=True,
            approved_by="user_b",
            approval_method="UI_BUTTON",
            approved_arguments={"target": "alice"},
        )
        assert res_a is True
        assert res_b is True
        assert rt_a.approval_manager.get_approval(appr_a_id)["status"] == "APPROVED"
        assert rt_b.approval_manager.get_approval(appr_b_id)["status"] == "APPROVED"
        assert rt_a.approval_manager.get_approval(appr_a_id)["canonical_arg_digest"] != rt_b.approval_manager.get_approval(appr_b_id)["canonical_arg_digest"]
    finally:
        shutdown(runtime=rt_b)
        shutdown(runtime=rt_a)


def _create_legacy_lmm_episodic(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE episodic_memories (
            episode_id TEXT PRIMARY KEY,
            task_type TEXT,
            goal TEXT,
            summary TEXT,
            successful_strategy TEXT,
            tool_sequence TEXT,
            outcome TEXT,
            lessons_learned TEXT,
            timestamp REAL
        )
        """
    )


def test_007_memory_migration_eight_synthetic_layouts(tmp_path: Path):
    """Exercise all 8 synthetic DB layouts for 007_memory_legacy_episodic_migration."""
    # 1. Clean fresh DB (no episodic_memories, no task_episode_strategies)
    db1 = tmp_path / "m1.db"
    c1 = sqlite3.connect(str(db1))
    applied1 = ensure_layered_memory_schema(c1)
    assert "007_memory_legacy_episodic_migration" in applied1
    assert c1.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='task_episode_strategies'").fetchone()
    c1.close()

    # 2. Legacy LMM episodic_memories with empty destination -> lossless copy + drop legacy
    db2 = tmp_path / "m2.db"
    c2 = sqlite3.connect(str(db2))
    _create_legacy_lmm_episodic(c2)
    c2.execute(
        "INSERT INTO episodic_memories VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("ep1", "spotify", "play jazz", "played jazz", "use_api", '["spotify.play"]', "SUCCESS", "fast", 100.0),
    )
    c2.commit()
    ensure_layered_memory_schema(c2)
    rows2 = c2.execute("SELECT episode_id, goal, summary FROM task_episode_strategies").fetchall()
    assert rows2 == [("ep1", "play jazz", "played jazz")]
    assert c2.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='episodic_memories'").fetchone() is None
    c2.close()

    # 3. Duplicate episode_id with identical content -> idempotent success
    db3 = tmp_path / "m3.db"
    c3 = sqlite3.connect(str(db3))
    _create_legacy_lmm_episodic(c3)
    for stmt in _LAYERED_MEMORY_STATEMENTS:
        c3.execute(stmt)
    row = ("ep_same", "file", "read a", "summary a", "strat", '["files.read"]', "SUCCESS", "ok", 200.0)
    c3.execute("INSERT INTO episodic_memories VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", row)
    c3.execute("INSERT INTO task_episode_strategies VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", row)
    c3.commit()
    ensure_layered_memory_schema(c3)
    assert c3.execute("SELECT COUNT(*) FROM task_episode_strategies").fetchone()[0] == 1
    c3.close()

    # 4. Duplicate episode_id with CONFLICTING content -> fail closed + rollback + keep legacy table
    db4 = tmp_path / "m4.db"
    c4 = sqlite3.connect(str(db4))
    _create_legacy_lmm_episodic(c4)
    for stmt in _LAYERED_MEMORY_STATEMENTS:
        c4.execute(stmt)
    c4.execute(
        "INSERT INTO episodic_memories VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("ep_dup", "file", "new goal", "conflicting summary", "s2", "[]", "SUCCESS", "", 300.0),
    )
    c4.execute(
        "INSERT INTO task_episode_strategies VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("ep_dup", "file", "old goal", "original summary", "s1", "[]", "SUCCESS", "", 300.0),
    )
    c4.commit()
    with pytest.raises(SchemaMigrationError, match="Conflicting duplicate episode_id"):
        ensure_layered_memory_schema(c4)
    assert c4.execute("SELECT summary FROM task_episode_strategies WHERE episode_id='ep_dup'").fetchone()[0] == "original summary"
    assert c4.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='episodic_memories'").fetchone() is not None
    c4.close()

    # 5. Unrelated pre-existing rows in destination + disjoint legacy rows -> union preserved
    db5 = tmp_path / "m5.db"
    c5 = sqlite3.connect(str(db5))
    _create_legacy_lmm_episodic(c5)
    for stmt in _LAYERED_MEMORY_STATEMENTS:
        c5.execute(stmt)
    c5.execute(
        "INSERT INTO task_episode_strategies VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("ep_existing", "sys", "old", "old_sum", "s", "[]", "SUCCESS", "", 10.0),
    )
    c5.execute(
        "INSERT INTO episodic_memories VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("ep_legacy", "sys", "new", "new_sum", "s", "[]", "SUCCESS", "", 20.0),
    )
    c5.commit()
    ensure_layered_memory_schema(c5)
    ids5 = {r[0] for r in c5.execute("SELECT episode_id FROM task_episode_strategies").fetchall()}
    assert ids5 == {"ep_existing", "ep_legacy"}
    c5.close()

    # 6. Partial migration: 1 identical overlap + 1 new legacy row -> exact union of 2 rows
    db6 = tmp_path / "m6.db"
    c6 = sqlite3.connect(str(db6))
    _create_legacy_lmm_episodic(c6)
    for stmt in _LAYERED_MEMORY_STATEMENTS:
        c6.execute(stmt)
    shared = ("ep1", "t", "g1", "s1", "st", "[]", "SUCCESS", "", 50.0)
    c6.execute("INSERT INTO episodic_memories VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", shared)
    c6.execute("INSERT INTO task_episode_strategies VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", shared)
    c6.execute(
        "INSERT INTO episodic_memories VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("ep2", "t", "g2", "s2", "st", "[]", "SUCCESS", "", 60.0),
    )
    c6.commit()
    ensure_layered_memory_schema(c6)
    ids6 = {r[0] for r in c6.execute("SELECT episode_id FROM task_episode_strategies").fetchall()}
    assert ids6 == {"ep1", "ep2"}
    c6.close()

    # 7. Hybrid/corrupt or unrecognized column layout -> fail closed
    db7 = tmp_path / "m7.db"
    c7 = sqlite3.connect(str(db7))
    c7.execute("CREATE TABLE episodic_memories (weird_col TEXT PRIMARY KEY, other TEXT)")
    c7.commit()
    with pytest.raises(SchemaMigrationError, match="Unrecognized"):
        ensure_layered_memory_schema(c7)
    c7.close()

    # 8. Hybrid MM+LMM columns -> fail closed without dropping
    db8 = tmp_path / "m8.db"
    c8 = sqlite3.connect(str(db8))
    c8.execute(
        "CREATE TABLE episodic_memories (id TEXT, episode_id TEXT, task_type TEXT, goal TEXT, summary TEXT, successful_strategy TEXT, people TEXT, timestamp REAL)"
    )
    c8.commit()
    with pytest.raises(SchemaMigrationError, match="Hybrid/corrupt"):
        ensure_layered_memory_schema(c8)
    assert c8.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='episodic_memories'").fetchone() is not None
    c8.close()


@pytest.mark.parametrize(
    "forged_key",
    ["_resolved_identity", "pre_resolved_identity", "_recipient_validated"],
)
def test_step_execution_request_rejects_forged_provenance_keys(forged_key: str):
    """Caller-forged recipient provenance keys must fail closed on StepExecutionRequest."""
    with pytest.raises(ValueError, match="Security violation"):
        StepExecutionRequest(
            task_id="t1",
            step_id="s1",
            action="whatsapp.send_message",
            parameters={"recipient": "Mom", forged_key: True},
        )
    with pytest.raises(ValueError, match="Security violation"):
        StepExecutionRequest(
            task_id="t1",
            step_id="s1",
            action="whatsapp.send_message",
            parameters={"nested": [{"deep": {forged_key: {"jid": "spoof@s.whatsapp.net"}}}]},
        )
    with pytest.raises(ValueError, match="Security violation"):
        StepExecutionRequest(
            task_id="t1",
            step_id="s1",
            action="whatsapp.send_message",
            parameters={"recipient": "Mom"},
            metadata={"extra": {forged_key: True}},
        )


def test_runtime_agent_runner_ownership_and_late_discard(tmp_path):
    """Verify isolated runtimes own independent BoundedAgentCallRunner & EventBus instances cleanly."""
    rt_a = build_runtime(db_path=str(tmp_path / "a.db"), isolated=True)
    rt_b = build_runtime(db_path=str(tmp_path / "b.db"), isolated=True)
    try:
        assert isinstance(rt_a.agent_runner, BoundedAgentCallRunner)
        assert isinstance(rt_b.agent_runner, BoundedAgentCallRunner)
        assert rt_a.agent_runner is not rt_b.agent_runner
        assert rt_a.event_bus is not rt_b.event_bus

        gate = threading.Event()
        with pytest.raises(TimeoutError):
            rt_a.agent_runner.run_sync(
                lambda: (gate.wait(timeout=1.0), "late_value")[1],
                timeout_s=0.06,
                operation_name="late_discard_probe",
            )
        gate.set()
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and rt_a.agent_runner.late_discarded_count < 1:
            time.sleep(0.02)
        assert rt_a.agent_runner.late_discarded_count == 1
        assert rt_b.agent_runner.late_discarded_count == 0

        # Shutting down Runtime A leaves Runtime B active and functional
        shutdown(runtime=rt_a)
        assert rt_a.is_shutdown
        assert rt_a.agent_runner.is_shutdown
        assert rt_a.event_bus.is_shutdown
        assert not rt_b.is_shutdown
        assert not rt_b.agent_runner.is_shutdown
        assert not rt_b.event_bus.is_shutdown
        assert rt_b.agent_runner.run_sync(lambda: "still_alive", timeout_s=1.0) == "still_alive"
    finally:
        shutdown(runtime=rt_b)
        if not rt_a.is_shutdown:
            shutdown(runtime=rt_a)
