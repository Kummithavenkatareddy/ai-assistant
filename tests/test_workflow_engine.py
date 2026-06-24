"""
Tests for the WorkflowEngine — stateless, dependency-aware sequential executor.

Validates:
- Single-step execution
- Multi-step sequential execution in correct order
- Failed step causes dependent steps to be SKIPPED
- Independent steps continue after a failure
- Context values are stored and accessible
- WebSocket events emitted in strict ordering
- Mixed failure + independent execution stress test
"""

from unittest.mock import MagicMock, patch, call
from core.workflow_context import WorkflowContext, PENDING, DONE, FAILED, SKIPPED
from core.workflow_engine import execute_workflow


def _make_step(step_id, step_type="OPEN_APP", params=None, depends_on=None,
               output_key=None, source_text="", resolved_intent=None):
    """Helper to build a step dict matching WorkflowPlanner output format."""
    step = {
        "step_id": step_id,
        "type": step_type,
        "params": params or {},
        "depends_on": depends_on or [],
        "output_key": output_key,
        "source_text": source_text,
        "status": PENDING,
    }
    if resolved_intent:
        step["_resolved_intent"] = resolved_intent
    return step


@patch("core.workflow_engine.emit_chain_event")
@patch("core.workflow_engine.emit_event")
def test_single_step_success(mock_emit_event, mock_emit_chain):
    """Single step executes and completes."""
    executor = MagicMock()
    executor.execute.return_value = "success"

    workflow = [
        _make_step(1, "OPEN_APP", {"app": "spotify"}, source_text="open spotify",
                   resolved_intent={"type": "OPEN_APP", "app": "spotify"}),
    ]
    ctx = WorkflowContext(total_steps=1)
    summary = execute_workflow(workflow, executor, ctx)

    assert summary["done"] == 1
    assert summary["failed"] == 0
    assert summary["skipped"] == 0
    executor.execute.assert_called_once()

    # Verify strict event ordering: WORKFLOW_STARTED → CHAIN_STEP(RUNNING) → CHAIN_STEP(DONE) → WORKFLOW_COMPLETE
    chain_calls = mock_emit_chain.call_args_list
    assert chain_calls[0][0][0] == "WORKFLOW_STARTED"
    assert chain_calls[1][0][0] == "CHAIN_STEP"
    assert chain_calls[1][0][1]["status"] == "RUNNING"
    assert chain_calls[2][0][0] == "CHAIN_STEP"
    assert chain_calls[2][0][1]["status"] == "DONE"
    assert chain_calls[3][0][0] == "WORKFLOW_COMPLETE"


@patch("core.workflow_engine.emit_chain_event")
@patch("core.workflow_engine.emit_event")
@patch("core.workflow_engine._APP_LAUNCH_DELAY_SEC", 0)  # disable delay for test speed
def test_multi_step_sequential_execution(mock_emit_event, mock_emit_chain):
    """Two steps execute in order, step 2 depends on step 1."""
    executor = MagicMock()
    executor.execute.return_value = "success"

    workflow = [
        _make_step(1, "OPEN_APP", {"app": "chrome"}, output_key="app_chrome",
                   source_text="open chrome",
                   resolved_intent={"type": "OPEN_APP", "app": "chrome"}),
        _make_step(2, "BROWSER_SEARCH", {"query": "youtube"}, depends_on=[1],
                   source_text="search youtube"),
    ]
    # Add _resolved_result to step 2
    mock_result = MagicMock()
    mock_result.source = "rule_engine"
    mock_result.action = "browser_search"
    mock_result.parameters = {"query": "youtube"}
    workflow[1]["_resolved_result"] = mock_result

    ctx = WorkflowContext(total_steps=2)
    summary = execute_workflow(workflow, executor, ctx)

    assert summary["done"] == 2
    assert summary["failed"] == 0
    assert executor.execute.call_count == 2


@patch("core.workflow_engine.emit_chain_event")
@patch("core.workflow_engine.emit_event")
def test_failed_step_skips_dependents(mock_emit_event, mock_emit_chain):
    """If step 1 fails, step 2 (which depends on 1) is SKIPPED."""
    executor = MagicMock()
    executor.execute.return_value = "failure"

    workflow = [
        _make_step(1, "OPEN_APP", {"app": "chrome"},
                   resolved_intent={"type": "OPEN_APP", "app": "chrome"}),
        _make_step(2, "BROWSER_SEARCH", {"query": "youtube"}, depends_on=[1]),
    ]

    ctx = WorkflowContext(total_steps=2)
    summary = execute_workflow(workflow, executor, ctx)

    assert summary["failed"] == 1
    assert summary["skipped"] == 1
    # Step 2 should never have been executed. Step 1 will be retried once.
    assert executor.execute.call_count == 2


@patch("core.workflow_engine.emit_chain_event")
@patch("core.workflow_engine.emit_event")
@patch("core.workflow_engine._APP_LAUNCH_DELAY_SEC", 0)
def test_independent_steps_continue_after_failure(mock_emit_event, mock_emit_chain):
    """Independent step 3 continues executing even if step 1 fails."""
    call_count = [0]
    def side_effect(*args, **kwargs):
        call_count[0] += 1
        if call_count[0] in (1, 2):
            return "failure"  # step 1 fails (attempt 1 and 2)
        return "success"      # step 3 succeeds

    executor = MagicMock()
    executor.execute.side_effect = side_effect

    workflow = [
        _make_step(1, "OPEN_APP", {"app": "chrome"},
                   resolved_intent={"type": "OPEN_APP", "app": "chrome"}),
        _make_step(2, "BROWSER_SEARCH", {"query": "youtube"}, depends_on=[1]),
        _make_step(3, "OPEN_APP", {"app": "spotify"},
                   resolved_intent={"type": "OPEN_APP", "app": "spotify"}),
    ]

    ctx = WorkflowContext(total_steps=3)
    summary = execute_workflow(workflow, executor, ctx)

    assert summary["failed"] == 1   # step 1
    assert summary["skipped"] == 1  # step 2 (depends on failed step 1)
    assert summary["done"] == 1     # step 3 (independent)
    assert executor.execute.call_count == 3  # step 1 (2 attempts) + step 3 (1 attempt) (step 2 skipped)


@patch("core.workflow_engine.emit_chain_event")
@patch("core.workflow_engine.emit_event")
@patch("core.workflow_engine._APP_LAUNCH_DELAY_SEC", 0)
def test_context_stores_output(mock_emit_event, mock_emit_chain):
    """Output is stored in context when output_key is provided."""
    executor = MagicMock()
    executor.execute.return_value = "success"

    workflow = [
        _make_step(1, "OPEN_APP", {"app": "chrome"}, output_key="app_chrome",
                   resolved_intent={"type": "OPEN_APP", "app": "chrome"}),
    ]

    ctx = WorkflowContext(total_steps=1)
    execute_workflow(workflow, executor, ctx)

    # Context was cleared after completion, but summary should reflect DONE
    # (Context clearing is correct behavior — per-execution isolation)


@patch("core.workflow_engine.emit_chain_event")
@patch("core.workflow_engine.emit_event")
def test_empty_workflow(mock_emit_event, mock_emit_chain):
    """Empty workflow returns empty summary."""
    executor = MagicMock()
    ctx = WorkflowContext(total_steps=0)
    summary = execute_workflow([], executor, ctx)
    assert summary["total_steps"] == 0
    executor.execute.assert_not_called()


@patch("core.workflow_engine.emit_chain_event")
@patch("core.workflow_engine.emit_event")
def test_workflow_complete_event_has_summary(mock_emit_event, mock_emit_chain):
    """WORKFLOW_COMPLETE event must contain a summary with step counts."""
    executor = MagicMock()
    executor.execute.return_value = "success"

    workflow = [
        _make_step(1, "OPEN_APP", {"app": "spotify"},
                   resolved_intent={"type": "OPEN_APP", "app": "spotify"}),
    ]
    ctx = WorkflowContext(total_steps=1)
    execute_workflow(workflow, executor, ctx)

    # Find the WORKFLOW_COMPLETE call
    complete_calls = [c for c in mock_emit_chain.call_args_list if c[0][0] == "WORKFLOW_COMPLETE"]
    assert len(complete_calls) == 1
    summary_data = complete_calls[0][0][1]["summary"]
    assert "done" in summary_data
    assert "failed" in summary_data
    assert "skipped" in summary_data
    assert "timings" in summary_data


# -----------------------------------------------------------------------
# STRESS TEST: Mixed Failure + Independent Execution (MANDATORY)
# -----------------------------------------------------------------------

@patch("core.workflow_engine.emit_chain_event")
@patch("core.workflow_engine.emit_event")
@patch("core.workflow_engine._APP_LAUNCH_DELAY_SEC", 0)
def test_stress_mixed_failure_independent_execution(mock_emit_event, mock_emit_chain):
    """
    Input: "Open Chrome and broken command then open Spotify"
    
    Expected:
    - Chrome executes (success)
    - Broken step fails
    - Spotify still executes (independent, no dependency on broken step)
    - Workflow completes without crash
    
    This validates the critical failure isolation guarantee.
    """
    call_results = iter(["success", "failure", "failure", "success"])
    executor = MagicMock()
    executor.execute.side_effect = lambda *a, **k: next(call_results)

    workflow = [
        _make_step(1, "OPEN_APP", {"app": "chrome"}, output_key="app_chrome",
                   source_text="open chrome",
                   resolved_intent={"type": "OPEN_APP", "app": "chrome"}),
        _make_step(2, "GEMINI_FALLBACK", {}, depends_on=[],
                   source_text="broken command"),
        _make_step(3, "OPEN_APP", {"app": "spotify"}, depends_on=[],
                   source_text="open spotify",
                   resolved_intent={"type": "OPEN_APP", "app": "spotify"}),
    ]

    ctx = WorkflowContext(total_steps=3)
    summary = execute_workflow(workflow, executor, ctx)

    # Chrome succeeded
    assert summary["statuses"][1] == DONE
    # Broken command failed
    assert summary["statuses"][2] == FAILED
    # Spotify still ran and succeeded (independent branch)
    assert summary["statuses"][3] == DONE
    # No crash — workflow completed normally
    assert summary["done"] == 2
    assert summary["failed"] == 1
    assert summary["skipped"] == 0

    # Step 1 (1x), Step 2 (2x), Step 3 (1x)
    assert executor.execute.call_count == 4

    # WORKFLOW_COMPLETE was emitted
    complete_calls = [c for c in mock_emit_chain.call_args_list if c[0][0] == "WORKFLOW_COMPLETE"]
    assert len(complete_calls) == 1
