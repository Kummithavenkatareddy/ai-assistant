"""
Phase 9F Scheduler Retention, Concurrency & Resource Endurance Benchmark (WP3 / WP4 / WP9).
Runs strictly offline under TESTING=1 against isolated temporary SQLite databases using
harmless fake read/sensitive adapters and deterministic verifiers.
Outputs:
- docs/audits/phase9f/06_RUNTIME_RESOURCE_BENCHMARKS.csv
- scratch/phase9f_benchmark_metrics.json
"""

from __future__ import annotations

import csv
import gc
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import tracemalloc
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_BENCH_TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
_BENCH_TMP_PATH = Path(_BENCH_TMP.name)
os.environ["TESTING"] = "1"
os.environ["PYDANTIC_AI_NO_BANNER"] = "1"
os.environ["SAM_DATA_DIR"] = str(_BENCH_TMP_PATH / "data")
os.environ["SAM_DATABASE_PATH"] = str(_BENCH_TMP_PATH / "data" / "bench_global.db")
os.environ["SAM_LOG_DIR"] = str(_BENCH_TMP_PATH / "logs")

import logging
import psutil

from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from contracts.action_result import ActionResult
from contracts.agents.orchestration import OrchestrationRequest, TaskModificationRequest
from contracts.schemas import PermissionLevel, ToolSchema
from contracts.task_state import CanonicalTaskState
from execution.tools.base import BaseTool
from execution.verification.base import BaseVerifier
from interaction.input_pipeline import UnifiedInputPipeline

logging.getLogger("sam").setLevel(logging.ERROR)
logging.getLogger("SAM.V2.Planner").setLevel(logging.ERROR)


class _BenchReadTool(BaseTool):
    def __init__(self, name: str = "file.read") -> None:
        super().__init__(
            name=name,
            description=f"Benchmark fake {name}",
            input_schema=ToolSchema(name=name, description="Fake benchmark read", parameters={}),
            permission_level=PermissionLevel.READ_ONLY,
            has_verification=True,
        )
        self.delay_s: float = 0.0
        self.call_count: int = 0

    def _do_execute(self, params, context=None, cancellation_token=None):
        if self.delay_s > 0:
            time.sleep(self.delay_s)
        self.call_count += 1
        return ActionResult(
            success=True,
            action=self.name,
            data={"ok": True, "params": dict(params or {})},
            message="ok",
            verified=True,
            verification_status="VERIFIED",
        )

    def verify(self, params, result, context=None):
        result.verified = True
        result.verification_status = "VERIFIED"
        return result


class _BenchConfirmTool(BaseTool):
    def __init__(self, name: str = "file.delete") -> None:
        super().__init__(
            name=name,
            description=f"Benchmark fake confirm {name}",
            input_schema=ToolSchema(name=name, description="Fake benchmark confirm", parameters={}),
            permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
            has_verification=True,
        )
        self.call_count: int = 0

    def _do_execute(self, params, context=None, cancellation_token=None):
        self.call_count += 1
        return ActionResult(
            success=True,
            action=self.name,
            data={"deleted": True},
            message="deleted",
            verified=True,
            verification_status="VERIFIED",
        )

    def verify(self, params, result, context=None):
        result.verified = True
        result.verification_status = "VERIFIED"
        return result


class _BenchVerifier(BaseVerifier):
    def verify(self, action_result: ActionResult, context: Dict[str, Any] | None = None) -> ActionResult:
        action_result.verified = True
        action_result.verification_status = "VERIFIED"
        action_result.verification_details = {"source": "bench_verifier"}
        return action_result


def _percentile(vals: List[float], pct: float) -> float:
    if not vals:
        return 0.0
    ordered = sorted(vals)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 3)


def _seed_task(
    rt,
    tid: str,
    *,
    goal: str,
    tool_name: str,
    args: Dict[str, Any],
    status: str = "RUNNING",
    permission_level: str = "READ_ONLY",
    session_id: str = "bench_sess",
) -> str:
    pid = f"plan_{tid}_v1"
    rt.task_store.create_canonical_task_once(
        CanonicalTaskState(
            task_id=tid,
            goal=goal,
            session_id=session_id,
            conversation_id="conv_bench",
            status=status,
            active_plan_id=pid,
            active_plan_version=1,
        )
    )
    rt.task_store.persist_lifecycle_event(
        tid,
        "REQUEST_ACCEPTED",
        {"task_id": tid, "goal": goal, "session_id": session_id, "conversation_id": "conv_bench"},
    )
    steps = [
        {
            "task_id": f"{tid}:v1:s1",
            "step_id": "s1",
            "parent_task_id": tid,
            "session_id": session_id,
            "goal": goal,
            "tool_name": tool_name,
            "tool_arguments": dict(args or {}),
            "dependencies": [],
            "permission_level": permission_level,
            "status": "CREATED",
            "input_context": {
                "parent_task_id": tid,
                "plan_id": pid,
                "plan_version": 1,
                "step_id": "s1",
            },
            "required_resources": [],
            "timeout": 30.0,
        }
    ]
    rt.task_store.save_task_plan(
        pid,
        tid,
        1,
        {"graph_id": pid, "goal": goal, "tasks": steps},
        status="VALIDATED",
    )
    return pid


def _build_bench_runtime(tmp_dir: Path, name: str, read_tool: BaseTool, confirm_tool: BaseTool | None = None):
    db_file = tmp_dir / f"{name}.db"
    rt = build_runtime(isolated=True, db_path=str(db_file))
    rt.scheduler.tool_calling_layer.registry.register(read_tool, overwrite=True)
    rt.scheduler.verifier_agent.registry.register_verifier(read_tool.name, _BenchVerifier())
    if confirm_tool is not None:
        rt.scheduler.tool_calling_layer.registry.register(confirm_tool, overwrite=True)
        rt.scheduler.verifier_agent.registry.register_verifier(confirm_tool.name, _BenchVerifier())
    # Force immediate offline fallback instead of waiting 30s on live gateway timeouts
    async def _offline_fail(*args, **kwargs):
        raise RuntimeError("Offline benchmark mode: live LLM call disabled.")

    for agent_obj in (rt.planner_agent, rt.main_agent):
        model_obj = getattr(agent_obj, "model", None)
        if model_obj is not None and hasattr(model_obj, "mock_inference"):
            model_obj.mock_inference = _offline_fail

    # Prevent offline benchmark from loading multi-GB OpenVINO local conversation model (Qwen3-4B) or Kokoro TTS
    import providers.llm.gateway as _gw
    import interaction.voice.speak as _speak_mod
    def _offline_bench_chat(*args, **kwargs):
        return {"text": "Offline benchmark status response.", "provider": "offline_bench", "model": "mock"}
    _gw.generate_chat = _offline_bench_chat
    _speak_mod.speak = lambda text, completed_event=None, request_id=None: (completed_event.set() if completed_event else None)
    return rt, db_file


def _count_durable_rows(db_file: Path) -> tuple[int, int]:
    conn = sqlite3.connect(str(db_file))
    try:
        parents = conn.execute("SELECT COUNT(*) FROM canonical_tasks WHERE parent_task_id IS NULL OR parent_task_id=''").fetchone()[0]
        plans = conn.execute("SELECT COUNT(*) FROM task_plans").fetchone()[0]
        return int(parents), int(plans)
    finally:
        conn.close()


def _resource_lease_count(rt) -> int:
    rm = getattr(rt.scheduler, "resource_manager", None)
    if rm is None:
        return 0
    for attr in ("_active_leases", "_locks", "active_leases"):
        val = getattr(rm, attr, None)
        if isinstance(val, (dict, set, list)):
            return len(val)
    return 0


def _measure_workload(
    workload_id: str,
    description: str,
    tmp_dir: Path,
    fn,
) -> Dict[str, Any]:
    gc.collect()
    proc = psutil.Process()
    rss_before_mb = round(proc.memory_info().rss / (1024 * 1024), 2)
    threads_before = threading.active_count()

    read_tool = _BenchReadTool("browser.search")
    confirm_tool = _BenchConfirmTool("file.delete")
    rt, db_file = _build_bench_runtime(tmp_dir, workload_id, read_tool, confirm_tool)

    tracemalloc.start(1)
    try:
        rss_samples: List[float] = [rss_before_mb]
        thread_samples: List[int] = [threads_before]
        t_start = time.perf_counter()
        res = fn(rt, read_tool, confirm_tool, proc, rss_samples, thread_samples)
        elapsed_s = max(0.001, time.perf_counter() - t_start)

        cur_b, peak_b = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    drain_deadline = time.time() + 10.0
    while time.time() < drain_deadline:
        st_chk = rt.scheduler.get_retention_stats()
        if st_chk["in_flight_tasks"] == 0 and st_chk["active_futures"] == 0:
            break
        time.sleep(0.01)
    rt.scheduler.sweep_retired_graphs()
    gc.collect()
    rss_after_mb = round(proc.memory_info().rss / (1024 * 1024), 2)
    threads_after = threading.active_count()
    sched_stats = rt.scheduler.get_retention_stats()
    settle_stats = rt.orchestrator._modification_coordinator.get_settlement_stats()
    leases_after = _resource_lease_count(rt)
    parents_cnt, plans_cnt = _count_durable_rows(db_file)
    active_workers = int(getattr(rt.scheduler, "_active_workers", 0) or 0)
    queue_depth = rt.scheduler._ready_queue.qsize() if hasattr(rt.scheduler, "_ready_queue") else 0

    shutdown(rt)
    gc.collect()
    rss_post_shutdown_mb = round(psutil.Process().memory_info().rss / (1024 * 1024), 2)

    count = int(res["task_count"])
    dispatch_ms = res.get("dispatch_ms", [])
    completion_ms = res.get("completion_ms", [])

    max_ret = int(getattr(rt.scheduler, "_max_retained_terminal_graphs", 16) or 16)
    bounded_ok = (
        sched_stats["graphs"] <= max_ret
        and sched_stats["tasks"] <= max_ret * 4
        and sched_stats["graph_results"] <= max_ret
        and sched_stats["graph_cancellations"] <= max_ret
        and sched_stats.get("retired_graph_results", 0) <= 64
        and sched_stats.get("retired_graph_ids", 0) <= 1024
        and settle_stats["active_settlements"] == 0
    )

    return {
        "workload_id": workload_id,
        "description": description,
        "task_count": count,
        "elapsed_s": round(elapsed_s, 3),
        "tasks_per_sec": round(count / elapsed_s, 2),
        "dispatch_latency_p50_ms": _percentile(dispatch_ms, 50),
        "dispatch_latency_p95_ms": _percentile(dispatch_ms, 95),
        "completion_latency_p50_ms": _percentile(completion_ms, 50),
        "completion_latency_p95_ms": _percentile(completion_ms, 95),
        "rss_before_mb": rss_before_mb,
        "rss_peak_mb": round(max(rss_samples + [rss_after_mb]), 2),
        "rss_after_mb": rss_after_mb,
        "rss_post_shutdown_mb": rss_post_shutdown_mb,
        "rss_delta_mb": round(rss_after_mb - rss_before_mb, 2),
        "tracemalloc_current_kb_after": round(cur_b / 1024, 1),
        "tracemalloc_peak_kb": round(peak_b / 1024, 1),
        "scheduler_graphs_after": sched_stats["graphs"],
        "scheduler_tasks_after": sched_stats["tasks"],
        "scheduler_results_after": sched_stats["graph_results"],
        "scheduler_cancellations_after": sched_stats["graph_cancellations"],
        "retired_graph_ids_after": sched_stats.get("retired_graph_ids", 0),
        "retired_results_after": sched_stats.get("retired_graph_results", 0),
        "active_workers_after": active_workers,
        "thread_count_before": threads_before,
        "thread_count_during_peak": max(thread_samples + [threads_after]),
        "thread_count_after": threads_after,
        "queue_depth_after": queue_depth,
        "active_settlements_after": settle_stats["active_settlements"],
        "resource_leases_after": leases_after,
        "durable_parent_count": parents_cnt,
        "durable_plan_count": plans_cnt,
        "bounded_invariant_pass": bounded_ok,
    }


def _run_sequential(n: int):
    def _fn(rt, read_tool, confirm_tool, proc, rss_samples, thread_samples):
        dispatch_ms: List[float] = []
        completion_ms: List[float] = []
        coord = rt.orchestrator._modification_coordinator
        for i in range(n):
            tid = f"seq_{n}_{i}"
            _seed_task(rt, tid, goal=f"Seq task {i}", tool_name=read_tool.name, args={"origin": "A", "destination": f"D{i}"})
            t0 = time.perf_counter()
            g = coord._reconstruct_active_graph(
                rt.task_store.get_canonical_task(tid),
                rt.task_store.get_active_task_plan(tid),
                [],
            )
            t_d = (time.perf_counter() - t0) * 1000.0
            res = rt.scheduler.execute_graph(g, timeout=5.0)
            t_c = (time.perf_counter() - t0) * 1000.0
            assert res.status == "COMPLETED", f"{tid} status={res.status}"
            dispatch_ms.append(t_d)
            completion_ms.append(t_c)
            if i % max(1, n // 5) == 0:
                rss_samples.append(proc.memory_info().rss / (1024 * 1024))
                thread_samples.append(threading.active_count())
        return {"task_count": n, "dispatch_ms": dispatch_ms, "completion_ms": completion_ms}

    return _fn


def _run_parallel_batches(batches: int, width: int):
    def _fn(rt, read_tool, confirm_tool, proc, rss_samples, thread_samples):
        dispatch_ms: List[float] = []
        completion_ms: List[float] = []
        coord = rt.orchestrator._modification_coordinator
        for b in range(batches):
            futs = []
            for w in range(width):
                tid = f"par_{b}_{w}"
                _seed_task(rt, tid, goal=f"Par {b}-{w}", tool_name=read_tool.name, args={"origin": "X", "destination": f"Y{w}"})
                t0 = time.perf_counter()
                g = coord._reconstruct_active_graph(
                    rt.task_store.get_canonical_task(tid),
                    rt.task_store.get_active_task_plan(tid),
                    [],
                )
                sub = rt.scheduler.submit_graph(g)
                dispatch_ms.append((time.perf_counter() - t0) * 1000.0)
                futs.append((g.graph_id, t0))
            for gid, t0 in futs:
                deadline = time.time() + 30.0
                while time.time() < deadline:
                    res = rt.scheduler.get_graph_result(gid)
                    if res is not None:
                        break
                    time.sleep(0.01)
                completion_ms.append((time.perf_counter() - t0) * 1000.0)
            w_deadline = time.time() + 10.0
            while time.time() < w_deadline:
                st = rt.scheduler.get_retention_stats()
                if st["in_flight_tasks"] == 0 and st["active_futures"] == 0:
                    break
                time.sleep(0.01)
            rss_samples.append(proc.memory_info().rss / (1024 * 1024))
            thread_samples.append(threading.active_count())
        return {"task_count": batches * width, "dispatch_ms": dispatch_ms, "completion_ms": completion_ms}

    return _fn


def _run_supersessions(chains: int):
    def _fn(rt, read_tool, confirm_tool, proc, rss_samples, thread_samples):
        dispatch_ms: List[float] = []
        completion_ms: List[float] = []
        for i in range(chains):
            tid = f"sup_{i}"
            _seed_task(
                rt,
                tid,
                goal="Search buses from Bengaluru to Hyderabad",
                tool_name=read_tool.name,
                args={"origin": "Bengaluru", "destination": "Hyderabad"},
                status="PAUSED",
            )
            for v in range(2, 5):
                t0 = time.perf_counter()
                dest = f"City{v}"
                mres = rt.orchestrator.modify_task_detailed(
                    TaskModificationRequest(
                        parent_task_id=tid,
                        session_id="bench_sess",
                        updated_goal=f"Search buses from Bengaluru to {dest}",
                        updated_parameters={"destination": dest},
                    )
                )
                assert mres.accepted, f"mod failed: {mres.error_code}"
                completion_ms.append((time.perf_counter() - t0) * 1000.0)
                dispatch_ms.append(completion_ms[-1])
            rss_samples.append(proc.memory_info().rss / (1024 * 1024))
            thread_samples.append(threading.active_count())
        return {"task_count": chains * 3, "dispatch_ms": dispatch_ms, "completion_ms": completion_ms}

    return _fn


def _run_approval_cycles(n: int):
    def _fn(rt, read_tool, confirm_tool, proc, rss_samples, thread_samples):
        dispatch_ms: List[float] = []
        completion_ms: List[float] = []
        coord = rt.orchestrator._modification_coordinator
        for i in range(n):
            tid = f"appr_{i}"
            _seed_task(
                rt,
                tid,
                goal=f"Delete item {i}",
                tool_name=confirm_tool.name,
                args={"path": f"tmp_{i}.txt"},
                permission_level="CONFIRMATION_REQUIRED",
            )
            g = coord._reconstruct_active_graph(
                rt.task_store.get_canonical_task(tid),
                rt.task_store.get_active_task_plan(tid),
                [],
            )
            t0 = time.perf_counter()
            rt.orchestrator._schedule_parent(
                OrchestrationRequest(task_id=tid, goal=f"Delete item {i}", session_id="bench_sess"),
                g,
                wait_for_completion=False,
            )
            dispatch_ms.append((time.perf_counter() - t0) * 1000.0)
            # Wait for pending approval then resolve via Orchestrator
            deadline = time.time() + 5.0
            approved = False
            while time.time() < deadline:
                reqs = rt.approval_manager.list_pending_approvals(task_id=f"{tid}:v1:s1")
                if not reqs:
                    reqs = rt.approval_manager.list_pending_approvals(parent_task_id=tid)
                if reqs:
                    r_ap = rt.orchestrator.resolve_approval(
                        decision="APPROVED",
                        approval_id=reqs[0]["approval_id"],
                        parent_task_id=tid,
                        session_id="bench_sess",
                    )
                    approved = bool(r_ap.get("success", True))
                    break
                time.sleep(0.01)
            if approved:
                d2 = time.time() + 5.0
                while time.time() < d2:
                    st = rt.task_store.get_canonical_task(tid)
                    if st and st.status in ("COMPLETED", "FAILED"):
                        break
                    time.sleep(0.01)
            completion_ms.append((time.perf_counter() - t0) * 1000.0)
            rss_samples.append(proc.memory_info().rss / (1024 * 1024))
            thread_samples.append(threading.active_count())
        return {"task_count": n, "dispatch_ms": dispatch_ms, "completion_ms": completion_ms}

    return _fn


def _run_cancel_recovery(n: int):
    def _fn(rt, read_tool, confirm_tool, proc, rss_samples, thread_samples):
        dispatch_ms: List[float] = []
        completion_ms: List[float] = []
        for i in range(n):
            tid = f"can_{i}"
            _seed_task(rt, tid, goal=f"Cancel {i}", tool_name=read_tool.name, args={"idx": i}, status="PAUSED")
            t0 = time.perf_counter()
            ok = rt.orchestrator.cancel_task(tid, reason="Benchmark cancel")
            dispatch_ms.append((time.perf_counter() - t0) * 1000.0)
            assert ok
            rt.orchestrator.recover_durable_queue()
            completion_ms.append((time.perf_counter() - t0) * 1000.0)
            rss_samples.append(proc.memory_info().rss / (1024 * 1024))
            thread_samples.append(threading.active_count())
        return {"task_count": n, "dispatch_ms": dispatch_ms, "completion_ms": completion_ms}

    return _fn


def _run_mixed_conversation_and_dag(n: int):
    def _fn(rt, read_tool, confirm_tool, proc, rss_samples, thread_samples):
        dispatch_ms: List[float] = []
        completion_ms: List[float] = []
        coord = rt.orchestrator._modification_coordinator
        pipe = UnifiedInputPipeline(
            orchestrator=rt.orchestrator,
            main_agent=rt.main_agent,
            task_store=rt.task_store,
            approval_manager=rt.approval_manager,
        )
        for i in range(n):
            tid = f"mix_{i}"
            _seed_task(rt, tid, goal=f"Mix {i}", tool_name=read_tool.name, args={"origin": "M", "destination": f"N{i}"}, session_id="mix_sess")
            g = coord._reconstruct_active_graph(
                rt.task_store.get_canonical_task(tid),
                rt.task_store.get_active_task_plan(tid),
                [],
            )
            t0 = time.perf_counter()
            sub = rt.scheduler.submit_graph(g)
            assert sub.accepted
            # Concurrently submit fast status query via UnifiedInputPipeline
            req_id = pipe.submit("TEXT", "What is the status?", metadata={"session_id": "mix_sess"})
            dispatch_ms.append((time.perf_counter() - t0) * 1000.0)
            deadline = time.time() + 5.0
            while time.time() < deadline:
                if rt.scheduler.get_graph_result(g.graph_id) is not None:
                    break
                time.sleep(0.01)
            completion_ms.append((time.perf_counter() - t0) * 1000.0)
            rss_samples.append(proc.memory_info().rss / (1024 * 1024))
            thread_samples.append(threading.active_count())
        return {"task_count": n * 2, "dispatch_ms": dispatch_ms, "completion_ms": completion_ms}

    return _fn


def main() -> int:
    out_csv = ROOT / "docs" / "audits" / "phase9f" / "06_RUNTIME_RESOURCE_BENCHMARKS.csv"
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    out_json = ROOT / "scratch" / "phase9f_benchmark_metrics.json"
    out_json.parent.mkdir(parents=True, exist_ok=True)

    workloads = [
        ("WL-01_100_SEQUENTIAL", "100 sequential single-step tasks through scheduler", _run_sequential(100)),
        ("WL-02_1000_SEQUENTIAL", "1000 sequential single-step tasks (GAP-15 bounded retention stress)", _run_sequential(1000)),
        ("WL-03_PARALLEL_BATCHES", "4 parallel batches x 8 tasks (32 concurrent step dispatches)", _run_parallel_batches(4, 8)),
        ("WL-04_REPEATED_SUPERSESSIONS", "25 tasks x 3 live plan supersessions (v1->v4, 75 transitions)", _run_supersessions(25)),
        ("WL-05_APPROVAL_SUSPEND_RESUME", "20 CONFIRMATION_REQUIRED suspend/grant/resume cycles", _run_approval_cycles(20)),
        ("WL-06_CANCEL_RECOVERY", "20 cancel_task + recover_durable_queue durability cycles", _run_cancel_recovery(20)),
        ("WL-07_MIXED_CONVERSATION_DAG", "20 status turns interleaved with 20 background DAG steps", _run_mixed_conversation_and_dag(20)),
    ]

    rows: List[Dict[str, Any]] = []
    tmp_path = _BENCH_TMP_PATH / "workloads"
    tmp_path.mkdir(parents=True, exist_ok=True)
    for wid, desc, fn in workloads:
        row = _measure_workload(wid, desc, tmp_path, fn)
        rows.append(row)
        print(
            f"[BENCH] {wid}: tasks={row['task_count']} elapsed={row['elapsed_s']}s "
            f"rate={row['tasks_per_sec']}/s rss_delta={row['rss_delta_mb']}MB "
            f"graphs={row['scheduler_graphs_after']} retired={row['retired_graph_ids_after']} "
            f"bounded={row['bounded_invariant_pass']}",
            flush=True,
        )

    fieldnames = list(rows[0].keys())
    with out_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    out_json.write_text(json.dumps({"workloads": rows}, indent=2), encoding="utf-8")
    assert all(r["bounded_invariant_pass"] for r in rows), "One or more benchmark workloads violated bounded retention invariants!"
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
