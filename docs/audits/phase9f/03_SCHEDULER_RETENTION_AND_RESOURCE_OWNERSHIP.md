# Scheduler Registry Retention & Bounded Resource Ownership Report (WP3 / GAP-15)

**Addresses:** Original Phase 9A `GAP-15` (Unbounded In-Memory Registries in `DeterministicScheduler`) and `GAP-18` (Enforced Canonical Execution Identity).  
**Primary Authoritative File:** [scheduler.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/scheduling/scheduler.py)  
**Verified By:** `tests/orchestration/test_phase9f_runtime_stabilization.py::test_wp3_*` and [06_RUNTIME_RESOURCE_BENCHMARKS.csv](file:///c:/Users/kvred/projects/ai-assistant/docs/audits/phase9f/06_RUNTIME_RESOURCE_BENCHMARKS.csv).

---

## 1. Root Cause & Compatibility Constraint

Before Phase 9F, `DeterministicScheduler` retained completed and cancelled entries indefinitely inside:
- `_graphs`
- `_tasks`
- `_graph_to_tasks`
- `_task_to_graph`
- `_graph_cancellations`
- `_task_cancellations`
- `_graph_events`
- `_graph_results`

Over long server uptimes, every executed graph permanently incremented heap usage (`O(N)` growth). Conversely, naive immediate deletion on completion breaks synchronous tests and immediate callers that inspect `scheduler._graphs`, `scheduler._graph_results`, or `scheduler.get_graph_result(gid)` right after `execute_graph(...)` returns.

---

## 2. Bounded Retention Design Implemented in `DeterministicScheduler`

1. **Bounded Hot Terminal LRU Window (`max_retained_terminal_graphs = 16` default):**
   - Upon terminal completion, graphs enter `_terminal_graph_order` (FIFO/LRU order). Once terminal count exceeds `_max_retained_terminal_graphs`, the oldest eligible settled terminal graphs are automatically retired via `retire_graph(...)` / `sweep_retired_graphs(...)`.
2. **Bounded Retired Tombstone & Result Caches:**
   - `_retired_graph_results`: capped at **`64`** entries (`OrderedDict`/FIFO eviction) so immediate post-retirement `get_graph_result(graph_id)` queries succeed cleanly in constant memory.
   - `_retired_graph_ids`: capped at **`1024`** entries so stale duplicate submissions of recently retired `graph_id`s continue to be rejected without unbounded set growth.
3. **Strict Non-Eviction Safety Rules (Wait / Uncertain / In-Flight Protection):**
   - A graph is **never** eligible for retirement if ANY of the following holds:
     - Active / non-terminal step exists
     - Any step is in `WAITING_FOR_CONFIRMATION` or `OUTCOME_UNKNOWN` (or `TaskStateStore` parent is non-terminal / uncertain)
     - `_in_flight_tasks`, `_active_futures`, or `_completion_callbacks` reference the graph
     - Graph ID or `parent_task_id` is currently in `_fenced_graph_ids` / `_fenced_parents`
     - Unnotified settlement waiters exist on the graph
4. **Thread-Safe Introspection & Explicit Sweep API:**
   - `retire_graph(graph_id)`: atomically cleans `_graphs`, `_tasks` belonging to that graph, `_graph_to_tasks`, `_task_to_graph`, `_graph_cancellations`, `_task_cancellations`, `_graph_events`, and `_graph_results`.
   - `sweep_retired_graphs(*, keep_recent: int = 0)`: explicitly prunes settled terminal graphs down to `keep_recent` while honoring all safety guards.
   - `get_graph_result(graph_id)`: checks `_graph_results` and falls back cleanly to `_retired_graph_results`.
   - `get_retention_stats()`: reports exact live lengths for all 17 scheduler collections (`graphs`, `tasks`, `graph_to_tasks`, `task_to_graph`, `graph_cancellations`, `task_cancellations`, `graph_events`, `graph_results`, `active_futures`, `in_flight_tasks`, `completion_callbacks`, `fenced_parents`, `fenced_graph_ids`, `terminal_graph_order`, `retired_graph_results`, `retired_graph_ids`, `settlement_waiters`).

---

## 3. Canonical Execution Identity Enforcement (`GAP-18`)

Inside `DeterministicScheduler._execute_task_worker`:
- Every step dispatch validates `parent_task_id`, `step_id`, `tool_name`, `attempt_id`, `input_context["plan_id"]`, and `input_context["plan_version"]`.
- Unauthenticated or synthetic steps lacking canonical execution identity are rejected fail-closed with `error_code = "MISSING_CANONICAL_IDENTITY"` before invoking `ToolCallingLayer`.
- Observed during Phase 9F testing: `VerificationRequest` requires `plan_version: str`; fixed `scheduler.py` line 1603 to pass `str(identity["plan_version"])` so verification requests never raise Pydantic `ValidationError` on integer `plan_version`.

---

## 4. Empirical Verification Summary

- **`test_wp3_scheduler_retires_terminal_graphs_while_preserving_active_and_waiting_and_unknown`**:
  - Executes 6 canonical tasks with `_max_retained_terminal_graphs=2` -> verifies active `_graphs <= 2`, `_tasks <= 2`, `_graph_results <= 2`, `_graph_cancellations <= 2`, `_retired_graph_ids >= 4`, duplicate retired `graph_id` rejected (`sub.accepted is False`), and `OUTCOME_UNKNOWN` graphs preserved across `sweep_retired_graphs(keep_recent=0)`.
- **`test_wp3_concurrent_retirement_sweep_and_worker_completion_race`**:
  - Concurrent background sweeper thread calling `sweep_retired_graphs(keep_recent=2)` continuously during 15 live task executions completes with `0` exceptions and exact bounded counts.
- **Endurance Benchmark (`WL-01` & `WL-02`, `100` & `1,000` sequential tasks in [06_RUNTIME_RESOURCE_BENCHMARKS.csv](file:///c:/Users/kvred/projects/ai-assistant/docs/audits/phase9f/06_RUNTIME_RESOURCE_BENCHMARKS.csv))**:
  - `WL-02_1000_SEQUENTIAL`: `1000` completed tasks in `346.886s`, `rss_delta_mb = 16.82 MB`, `tracemalloc_current_kb_after = 15771.4 KB` (`~15.8 KB/task`), `scheduler_graphs_after = 0`, `scheduler_tasks_after = 0`, `retired_graph_ids_after = 1000`, `retired_results_after = 64` (strictly capped), `bounded_invariant_pass = True`.
