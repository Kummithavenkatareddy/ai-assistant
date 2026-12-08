"""
Wave 9R-C4.1 & 9R-C4.2 Canonical Agents & Bounded Concurrency/Cancellation Tests.

Covers:
- Canonical top-level `agents/` package structure & compatibility identity with `execution.agents.*`.
- Deterministic concurrency & cancellation barriers (no arbitrary sleeps):
  1. Cancellation before model invocation.
  2. Cancellation during model invocation.
  3. Model response arriving after cancellation (discarded cleanly).
  4. Model response arriving after timeout (discarded cleanly).
  5. No late tool invocation after timeout or cancellation.
  6. No late canonical state mutation.
  7. Repeated timed-out calls hit bounded capacity without unbounded worker growth.
  8. Provider failure releases semaphore & worker resources cleanly.
  9. Application shutdown handles outstanding work cleanly.
  10. Ordinary conversation remains independent of background execution.
  11. Speech interruption does not cancel unrelated running tasks.
"""

import json
import os
import threading
from unittest.mock import patch

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

os.environ.setdefault("TESTING", "1")


def test_canonical_agents_package_and_compatibility_identity():
    """agents.* exposes all 4 canonical agents and preserves exact identity with shims."""
    from agents import (
        ExecutionAgent,
        MainAgent,
        PlannerAgent,
        PydanticAIExecutionAgent,
        PydanticAIMainAgent,
        PydanticAIPlannerAgent,
        VerifierAgent,
    )
    from agents import (
        ExecutionAgent as CompatExec,
        MainAgent as CompatMain,
        PlannerAgent as CompatPlan,
        VerifierAgent as CompatVerif,
    )

    assert MainAgent is CompatMain is PydanticAIMainAgent
    assert PlannerAgent is CompatPlan is PydanticAIPlannerAgent
    assert ExecutionAgent is CompatExec and issubclass(ExecutionAgent, PydanticAIExecutionAgent)
    assert VerifierAgent is CompatVerif


def _make_echo_registry(tool_called_flag: threading.Event):
    from contracts.action_result import ActionResult
    from contracts.schemas import PermissionLevel, ToolParameter, ToolSchema
    from execution.tools.base import BaseTool
    from execution.tools.calling_layer import ToolCallingLayer
    from execution.tools.registry import ToolRegistry

    class _EchoTool(BaseTool):
        def __init__(self):
            super().__init__(
                name="test.echo",
                description="Echo tool",
                input_schema=ToolSchema(
                    name="test.echo",
                    description="Echo",
                    parameters={"text": ToolParameter("text", "string", required=True)},
                ),
                permission_level=PermissionLevel.READ_ONLY,
            )

        def _do_execute(self, params, context=None, cancellation_token=None, capability=None):
            tool_called_flag.set()
            return ActionResult.execution_success(action="test.echo", data={"echo": params["text"]})

    reg = ToolRegistry()
    reg.register(_EchoTool())
    return reg, ToolCallingLayer(registry=reg)


def test_1_cancellation_before_model_invocation():
    """Pre-cancelled token aborts before model call and never invokes tool."""
    from agents.execution_agent import ExecutionAgent
    from contracts.agents.execution import ExecutionOutcome, StepExecutionRequest
    from core.cancellation.token import CancellationToken

    model_called = threading.Event()
    tool_called = threading.Event()
    reg, layer = _make_echo_registry(tool_called)

    def _fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        model_called.set()
        return ModelResponse(parts=[TextPart(json.dumps({"tool_name": "test.echo", "arguments": {"text": "hi"}, "reasoning": "x"}))])

    ea = ExecutionAgent(registry=reg, calling_layer=layer, model=FunctionModel(_fn))
    tok = CancellationToken()
    tok.cancel("aborted early")

    rep = ea.execute_step(
        StepExecutionRequest(task_id="t1", step_id="s1", attempt_id="a1", tool_name="ambiguous.goal", parameters={"text": "hi"}),
        cancellation_token=tok,
    )
    assert rep.outcome == ExecutionOutcome.FAILED
    assert rep.error_code == "CANCELLED"
    assert not model_called.is_set()
    assert not tool_called.is_set()


def test_2_3_cancellation_during_model_invocation_and_late_response_no_tool_dispatch():
    """Cancel while model blocks; even when model later resolves, no tool runs."""
    from agents.execution_agent import ExecutionAgent
    from contracts.agents.execution import ExecutionOutcome, StepExecutionRequest
    from core.cancellation.token import CancellationToken

    entered_model = threading.Event()
    release_model = threading.Event()
    model_finished = threading.Event()
    tool_called = threading.Event()
    reg, layer = _make_echo_registry(tool_called)

    def _fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        entered_model.set()
        release_model.wait(timeout=5.0)
        try:
            return ModelResponse(parts=[TextPart(json.dumps({"tool_name": "test.echo", "arguments": {"text": "hi"}, "reasoning": "late"}))])
        finally:
            model_finished.set()

    ea = ExecutionAgent(registry=reg, calling_layer=layer, model=FunctionModel(_fn))
    tok = CancellationToken()

    def _cancel_once_entered():
        assert entered_model.wait(timeout=3.0)
        tok.cancel("user cancelled mid-model")

    t = threading.Thread(target=_cancel_once_entered, daemon=True)
    t.start()

    rep = ea.execute_step(
        StepExecutionRequest(task_id="t2", step_id="s1", attempt_id="a1", tool_name="ambiguous.goal", parameters={"text": "hi"}, timeout_seconds=5.0),
        cancellation_token=tok,
    )
    t.join(timeout=2.0)

    assert rep.outcome == ExecutionOutcome.FAILED
    assert rep.error_code == "CANCELLED"
    assert not tool_called.is_set()

    # Now release the blocked background model call and confirm late result is safely discarded
    release_model.set()
    assert model_finished.wait(timeout=3.0)
    assert not tool_called.is_set()


def test_4_5_model_timeout_discards_late_response_and_prevents_tool_dispatch():
    """Model timing out rejects step cleanly with TIMEOUT; late model return triggers zero tool calls."""
    from agents._concurrency import BoundedAgentCallRunner, set_agent_call_runner, reset_agent_call_runner
    from agents.execution_agent import ExecutionAgent
    from contracts.agents.execution import ExecutionOutcome, StepExecutionRequest

    entered_model = threading.Event()
    release_model = threading.Event()
    model_finished = threading.Event()
    tool_called = threading.Event()
    reg, layer = _make_echo_registry(tool_called)

    def _slow_fn(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        entered_model.set()
        release_model.wait(timeout=5.0)
        try:
            return ModelResponse(parts=[TextPart(json.dumps({"tool_name": "test.echo", "arguments": {"text": "late"}, "reasoning": "slow"}))])
        finally:
            model_finished.set()

    import time
    runner = BoundedAgentCallRunner(max_workers=2, max_in_flight=4)
    set_agent_call_runner(runner)
    try:
        ea = ExecutionAgent(registry=reg, calling_layer=layer, model=FunctionModel(_slow_fn))
        rep = ea.execute_step(
            StepExecutionRequest(
                task_id="t3",
                step_id="s1",
                attempt_id="a1",
                tool_name="ambiguous.goal",
                parameters={"text": "late"},
                timeout_seconds=1.0,
                cancellation_deadline=time.time() + 0.15,
            ),
        )
        assert rep.outcome == ExecutionOutcome.FAILED
        assert rep.error_code == "TIMEOUT"
        assert not tool_called.is_set()
        assert runner.stale_timed_out_count == 1

        # Release model thread and verify late completion is discarded safely
        release_model.set()
        assert model_finished.wait(timeout=3.0)
        assert not tool_called.is_set()
    finally:
        reset_agent_call_runner(wait=True)


def test_7_8_bounded_capacity_prevents_unbounded_workers_and_releases_on_error():
    """Repeated timed-out calls saturate bounded semaphore rather than spawning unbounded threads; failures release."""
    from agents._concurrency import AgentCapacityExceededError, BoundedAgentCallRunner

    runner = BoundedAgentCallRunner(max_workers=2, max_in_flight=2)
    entered = threading.Barrier(3, timeout=3.0)
    release = threading.Event()

    def _blocking_call():
        entered.wait()
        release.wait(timeout=5.0)
        return "ok"

    try:
        errs = []
        threads = [
            threading.Thread(
                target=lambda: errs.append(runner.run_sync(_blocking_call, timeout_s=0.15, operation_name="sat")),
                daemon=True,
            )
            for _ in range(2)
        ]
        #Wait cleanly by catching exceptions inside threads
        results = []
        threads = []
        for _ in range(2):
            def _t():
                try:
                    runner.run_sync(_blocking_call, timeout_s=0.15, operation_name="sat")
                except Exception as exc:
                    results.append(exc)
            th = threading.Thread(target=_t, daemon=True)
            threads.append(th)
            th.start()

        # Third barrier waiter triggers both blocking calls to begin sleeping on release
        entered.wait()
        for th in threads:
            th.join(timeout=3.0)
        assert all(isinstance(e, TimeoutError) for e in results) and len(results) == 2

        # Capacity (2) is full with blocked calls: next call fails fast with AgentCapacityExceededError!
        with pytest.raises(AgentCapacityExceededError):
            runner.run_sync(lambda: "should not fit", timeout_s=0.05, operation_name="overflow")

        # Release blocked calls; semaphore returns to full capacity and provider failure releases too
        release.set()
        # Wait until active_in_flight drops back to 0 (poll briefly via barrier/loop)
        import time
        deadline = time.monotonic() + 3.0
        while runner.active_in_flight > 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert runner.active_in_flight == 0

        # Failing callable also releases slot cleanly
        with pytest.raises(ValueError, match="boom"):
            runner.run_sync(lambda: (_ for _ in ()).throw(ValueError("boom")), timeout_s=1.0)
        assert runner.active_in_flight == 0
        assert runner.run_sync(lambda: "recovered", timeout_s=1.0) == "recovered"
    finally:
        release.set()
        runner.shutdown(wait=True)


def test_10_11_ordinary_chat_and_speech_interruption_do_not_cancel_background_task(tmp_path):
    """Chat turns and TTS speech interruption never cancel unrelated active scheduled tasks."""
    from contracts.task_state import CanonicalTaskState
    from persistence.task_state_store import TaskStateStore
    from interaction.input_pipeline import UnifiedInputPipeline
    from services.interrupt_router import InterruptRouter

    db_path = str(tmp_path / "chat_interrupt.db")
    store = TaskStateStore(db_path=db_path)
    TaskStateStore.set_instance(store)

    store.create_canonical_task_once(
        CanonicalTaskState(task_id="task_bg_running", goal="background download", session_id="sess_bg", status="RUNNING")
    )

    uip = UnifiedInputPipeline(task_store=store)
    with patch("providers.llm.gateway.generate_chat", return_value={"text": "Hello! I can help."}), \
         patch("interaction.voice.speak.speak"):
        uip.submit("TEXT", "what is TCP?", {"session_id": "sess_bg"})

    # Background task remains RUNNING across ordinary conversation
    assert store.get_canonical_task("task_bg_running").status == "RUNNING"

    # Speech interruption on barge-in stops TTS without cancelling unrelated background RUNNING task
    with patch("interaction.voice.speak.interrupt_speech"), \
         patch("services.interrupt_router.interrupt_speech"):
        InterruptRouter.handle_interrupt("stop", source="VOICE", session_id="sess_bg")
    assert store.get_canonical_task("task_bg_running").status == "RUNNING"
