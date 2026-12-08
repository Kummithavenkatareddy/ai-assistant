# Bounded Agent Concurrency & Cooperative Cancellation Report

**Phase:** 9R-C4 (Wave `9R-C4.2`)  
**Implementation:** [agents/_concurrency.py](file:///c:/Users/kvred/projects/ai-assistant/agents/_concurrency.py) (`BoundedAgentCallRunner`, `AgentCapacityExceededError`, `get_agent_call_runner`, `reset_agent_call_runner`)

---

## 1. Architecture & Guarantees

`BoundedAgentCallRunner` replaces ad-hoc per-call `ThreadPoolExecutor(max_workers=1)` executors across canonical model-calling agents (`MainAgent.classify_sync`, `PydanticAIPlannerAgent.plan_sync`, `PydanticAIExecutionAgent._select_tool_via_model`):

- **Bounded Worker Pool & In-Flight Gate:** Single shared `ThreadPoolExecutor(max_workers=4)` paired with `threading.BoundedSemaphore(max_in_flight=8)`. Saturated calls raise `AgentCapacityExceededError` (a `TimeoutError` subclass) without spawning unbounded threads.
- **Cooperative Cancellation Wakeup:** Registers a callback on `CancellationToken` to set a condition event immediately when cancelled, waking blocked callers without polling sleep loops.
- **Late-Result Discard & Honest Thread Semantics:** If a worker thread resolves after timeout or cancellation, its output is ignored (`late_discarded_count`), never mutating state or dispatching downstream tools; active worker accounting decrements only when the OS thread actually unwinds.
- **Clean Lifecycle Integration:** `bootstrap/lifecycle.py:shutdown()` invokes `reset_agent_call_runner(wait=False)`.

---

## 2. Fail-Closed Model-Selection Hardening (`ExecutionAgent`)

In [agents/execution_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/execution_agent.py):
- Fixed `_select_tool_via_model` exception handling so `(UnknownToolError, CancellationError, TimeoutError, AgentCapacityExceededError)` always re-raise rather than falling back to permissive tool dispatch.
- Added post-selection cancellation & deadline re-checks immediately prior to `AgentHarness.execute_assigned_step(...)`.

---

## 3. AST Enforcement & Verification

- [tests/architecture/test_architecture_rules.py](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py) verifies via AST that no file in `agents/` other than `agents/_concurrency.py` imports `concurrent.futures.ThreadPoolExecutor`.
- [tests/agents/test_phase9r_c4_agents_and_concurrency.py](file:///c:/Users/kvred/projects/ai-assistant/tests/agents/test_phase9r_c4_agents_and_concurrency.py) (`6/6` passed) exercises barrier-synchronized saturation, cancellation wakeup, late-result discard, and barge-in interruption under `TESTING=1`.
- Guarded Probe Scenarios 12–15 verified capacity exhaustion, cooperative wakeup, pre-cancelled abort, and timeout non-fallback (`4/4` passed).
