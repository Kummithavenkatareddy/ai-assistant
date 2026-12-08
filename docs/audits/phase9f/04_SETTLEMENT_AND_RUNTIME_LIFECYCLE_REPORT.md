# Bounded Settlement Coordination & Runtime Lifecycle Report (WP4, WP7)

**Primary Files Modified:**
- [modification_coordinator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/lifecycle/modification_coordinator.py)
- [scheduler.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/scheduling/scheduler.py)
- [orchestrator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/orchestrator.py)
- [outcome_evaluator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/lifecycle/outcome_evaluator.py)
- [composition.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/composition.py)
- [lifecycle.py](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/lifecycle.py)
- [ollama_provider.py](file:///c:/Users/kvred/projects/ai-assistant/providers/llm/ollama_provider.py)
- [logger.py](file:///c:/Users/kvred/projects/ai-assistant/logs/logger.py)

---

## 1. WP4 — Bounded Event-Driven Settlement Coordination

### 1.1 Previous Defect
Async modification settlement spawned an unbounded daemon `threading.Thread` per request and polled SQLite/scheduler state every `20ms` in a busy loop, creating unbounded thread growth under bursty live modifications and risking orphaned threads after runtime shutdown.

### 1.2 Phase 9F Architecture
1. **Bounded Executor & Capacity Guard:**
   - Replaced per-request daemon threads in `TaskModificationCoordinator` with a shared `ThreadPoolExecutor(max_workers=2)` and `threading.BoundedSemaphore(MAX_PENDING_SETTLEMENTS=8)` (`active_settlements` tracked explicitly).
   - Overflow modification submissions exceeding 8 concurrent settlement waiters fail cleanly and explicitly with `ModificationStatus.REJECTED`, `error_code = "SETTLEMENT_CAPACITY_EXCEEDED"`.
2. **Event-Driven Waiter Wakeup (`register_settlement_waiter`):**
   - `DeterministicScheduler` notifies registered `threading.Event` waiters immediately when a parent's in-flight attempt settles (`_notify_settlement_waiters`) or on `scheduler.shutdown()`, replacing tight sleep loops with zero-waste wakeup.
3. **Graceful Shutdown & Non-Destructive Durability:**
   - `TaskModificationCoordinator.shutdown(wait=False)` sets `_shutdown_event`, wakes all waiting settlement futures immediately without activating partial replacement plans, and tears down the bounded executor.
   - `Orchestrator.shutdown()` delegates cleanly to both `_modification_coordinator.shutdown()` and `scheduler.shutdown()`.

### 1.3 Verified Settlement Scenarios
- `test_wp4_settlement_bounded_capacity_and_shutdown_preserves_durable_state`: verifies `SETTLEMENT_CAPACITY_EXCEEDED` on slot saturation, active `WAITING_FOR_SETTLEMENT` admission under bounded slots, and clean shutdown abort without corrupting active `v1` durable state in SQLite.
- `test_wp4_crash_restart_during_settlement_preserves_durable_recovery`: simulates runtime shutdown during `WAITING_FOR_SETTLEMENT`, restarts a fresh isolated `AppRuntime` against the same SQLite DB, runs `recover_durable_queue()`, and verifies `v1` remains consistent with zero partial `v2` activation.

---

## 2. WP7 — Multi-Runtime Isolation, Provider HTTP Sessions & Shutdown Hygiene

### 2.1 Lifecycle Hardening (`bootstrap/composition.py` & `bootstrap/lifecycle.py`)
1. **`runtime_generation` Monotonic Epoch & Rollback on Partial Failure:**
   - Added monotonic `runtime_generation` counter incremented per `build_runtime(...)`. If construction fails partway through `build_runtime`, already-initialized `orchestrator` / `scheduler` / DB resources are shut down cleanly on unwind.
2. **Scoped Global Resource Cleanup:**
   - `has_active_runtimes(excluding=rt)` checks whether other active `AppRuntime` instances remain alive in the process before closing process-wide HTTP provider sessions (`close_provider_sessions()`) or singleton state during `shutdown(rt)`.
   - `MainAgent(task_store=task_store, ...)` now receives explicit runtime-scoped `task_store` injection in both `can_adopt_orch` and fresh branches of `build_runtime(...)`, eliminating accidental reads against the global default DB during isolated runs.
3. **Provider HTTP Pooling Closure (`providers/llm/ollama_provider.py`):**
   - Routed Ollama `embeddings`, `health`, and `available_models` requests through the pooled `self._session` HTTP client cleanly closed by `close_provider_sessions()`.
4. **Teardown Stream Safety (`logs/logger.py` & `GAP-23`):**
   - Added `SafeStreamHandler` in `logs/logger.py` to degrade cleanly if a captured stderr stream has closed during pytest capture or background daemon shutdown, eliminating `ValueError: I/O operation on closed file`.

### 2.2 Verified Shutdown & Concurrency Scenario
- `test_wp7_isolated_runtime_shutdown_preserves_peer_http_sessions_and_bounded_runner`: proves shutting down `rt1` leaves peer `rt2` and shared provider HTTP sessions active until all runtimes close, and proves `BoundedAgentCallRunner` strictly raises `AgentCapacityExceededError` on saturation.
