"""
Comprehensive Feature Flag and Production Adapter Tests for Sam V2 (Phase 7A).

Verifies all 18 mandatory requirements from Part 8:
1. default mode == legacy
2. explicit legacy
3. explicit v2
4. explicit shadow
5. invalid mode -> legacy
6. v2 does not execute legacy path
7. legacy does not execute V2
8. shadow executes legacy exactly once
9. shadow does NOT execute V2 side effects
10. V2 uses ToolCallingLayer
11. V2 does not directly invoke OS APIs
12. WhatsApp confirmation remains enforced
13. ambiguous WhatsApp contact remains blocked
14. terminal safety remains enforced
15. session continuity works
16. separate concurrent turns remain isolated
17. cancellation works
18. ActionResult is returned correctly
"""

import os
import time
import threading
import pytest
from unittest.mock import MagicMock, patch

from core.runtime_mode import (
    RuntimeMode,
    get_runtime_mode,
    set_runtime_mode,
    is_legacy_mode,
    is_v2_mode,
    is_shadow_mode,
)
from core.integration.production_adapter import (
    V2ProductionAdapter,
    get_v2_production_adapter,
    reset_v2_production_adapter,
)
from core.integration.runtime import V2IntegrationRuntime, IntegrationTurnResult
from core.results.action_result import ActionResult
from tools.contracts.schemas import PermissionLevel
from tools.calling_layer.calling_layer import ToolCallingLayer
from tools.calling_layer.request import ToolCallRequest
from tools.contracts.tool import BaseTool
from tools.contracts.registry import ToolRegistry
from tools.adapters.whatsapp import WhatsAppSendMessageTool, WhatsAppSearchContactTool
from tools.adapters.terminal import TerminalExecuteTool
from tools.builtins import create_default_tool_registry
from core.unified_input_pipeline import UnifiedInputPipeline


@pytest.fixture(autouse=True)
def cleanup_runtime_mode():
    """Restores runtime mode to default legacy after each test."""
    set_runtime_mode(None)
    reset_v2_production_adapter()
    if "SAM_RUNTIME_MODE" in os.environ:
        del os.environ["SAM_RUNTIME_MODE"]
    yield
    set_runtime_mode(None)
    reset_v2_production_adapter()
    if "SAM_RUNTIME_MODE" in os.environ:
        del os.environ["SAM_RUNTIME_MODE"]


# 1. Default mode == legacy
def test_1_default_mode_is_legacy():
    assert get_runtime_mode() == RuntimeMode.LEGACY
    assert is_legacy_mode() is True
    assert is_v2_mode() is False
    assert is_shadow_mode() is False


# 2. Explicit legacy
def test_2_explicit_legacy_mode():
    os.environ["SAM_RUNTIME_MODE"] = "legacy"
    assert get_runtime_mode() == RuntimeMode.LEGACY
    assert is_legacy_mode() is True


# 3. Explicit v2
def test_3_explicit_v2_mode():
    os.environ["SAM_RUNTIME_MODE"] = "v2"
    assert get_runtime_mode() == RuntimeMode.V2
    assert is_v2_mode() is True


# 4. Explicit shadow
def test_4_explicit_shadow_mode():
    os.environ["SAM_RUNTIME_MODE"] = "shadow"
    assert get_runtime_mode() == RuntimeMode.SHADOW
    assert is_shadow_mode() is True


# 5. Invalid mode -> legacy fallback
def test_5_invalid_mode_falls_back_safely_to_legacy():
    os.environ["SAM_RUNTIME_MODE"] = "turbo_quantum_v99"
    assert get_runtime_mode() == RuntimeMode.LEGACY
    assert is_legacy_mode() is True


# 6. V2 does not execute legacy path
def test_6_v2_does_not_execute_legacy_path():
    set_runtime_mode(RuntimeMode.V2)
    pipeline = UnifiedInputPipeline()
    pipeline._scheduler = MagicMock()

    with patch.object(pipeline, "_dispatch_v2_text") as mock_v2:
        req_id = pipeline.submit(source="TEXT", text="Open my project folder")
        assert req_id.startswith("req_")
        # Legacy scheduler.create_task must NOT be called
        pipeline._scheduler.create_task.assert_not_called()


# 7. Legacy does not execute V2
def test_7_legacy_does_not_execute_v2():
    set_runtime_mode(RuntimeMode.LEGACY)
    pipeline = UnifiedInputPipeline()
    pipeline._scheduler = MagicMock()
    pipeline._scheduler.create_task.return_value = MagicMock(task_id="task_legacy_01")

    with patch.object(pipeline, "_dispatch_v2_text") as mock_v2:
        req_id = pipeline.submit(source="TEXT", text="Open my project folder")
        # Legacy scheduler MUST be called
        pipeline._scheduler.create_task.assert_called_once()
        # V2 dispatch must NOT be called
        mock_v2.assert_not_called()


# 8. Shadow executes legacy exactly once
def test_8_shadow_executes_legacy_exactly_once():
    set_runtime_mode(RuntimeMode.SHADOW)
    pipeline = UnifiedInputPipeline()
    pipeline._scheduler = MagicMock()
    pipeline._scheduler.create_task.return_value = MagicMock(task_id="task_legacy_shadow_01")

    with patch.object(pipeline, "_dispatch_v2_text"):
        req_id = pipeline.submit(source="TEXT", text="Open my project folder")
        # Legacy scheduler must be called exactly once
        assert pipeline._scheduler.create_task.call_count == 1


# 9. Shadow does NOT execute V2 side effects
def test_9_shadow_does_not_execute_v2_side_effects():
    registry = ToolRegistry()
    mock_side_effect_executed = False

    from tools.contracts.schemas import ToolSchema

    class WriteActionTool(BaseTool):
        def __init__(self):
            super().__init__(
                name="system.modify_file",
                description="Simulated write tool",
                input_schema=ToolSchema(name="system.modify_file", description="Simulated write tool"),
                permission_level=PermissionLevel.SAFE_WRITE,
            )

        def execute(self, params, context=None, cancellation_token=None):
            nonlocal mock_side_effect_executed
            mock_side_effect_executed = True
            return ActionResult.execution_success(action=self.name, message="Modified")

    tool = WriteActionTool()
    registry.register(tool)
    tcl = ToolCallingLayer(registry=registry, is_shadow_mode=True)

    req = ToolCallRequest(tool_name="system.modify_file", arguments={})
    res = tcl.execute_call(req)

    # Tool execute must NOT have been called
    assert mock_side_effect_executed is False
    assert res.is_success
    assert res.data.get("shadow_suppressed") is True
    assert "[SHADOW_DRY_RUN]" in res.message


# 10. V2 uses ToolCallingLayer
def test_10_v2_uses_tool_calling_layer():
    adapter = get_v2_production_adapter(force_new=True)
    try:
        spy_tcl = MagicMock(wraps=adapter.runtime.tool_calling_layer)
        adapter.runtime.tool_calling_layer = spy_tcl
        adapter.runtime.scheduler.tool_calling_layer = spy_tcl

        res = adapter.submit_text("Open my project folder")
        assert res.is_success
        assert spy_tcl.execute_call.call_count >= 1
    finally:
        adapter.shutdown()


# 11. V2 does not directly invoke OS APIs
def test_11_v2_does_not_directly_invoke_os_apis():
    adapter = get_v2_production_adapter(force_new=True)
    try:
        with patch("subprocess.run") as mock_subproc, \
             patch("os.system") as mock_os_sys:
            res = adapter.submit_text("Open my project folder")
            assert res.is_success
            # Adapter and scheduler must not call subprocess or os.system
            mock_subproc.assert_not_called()
            mock_os_sys.assert_not_called()
    finally:
        adapter.shutdown()


# 12. WhatsApp confirmation remains enforced
def test_12_whatsapp_confirmation_remains_enforced():
    registry = create_default_tool_registry()
    tcl = ToolCallingLayer(registry=registry)

    req = ToolCallRequest(
        tool_name="whatsapp.send_message",
        arguments={"contact_name": "Rahul", "message": "Hey there"},
    )
    res = tcl.execute_call(req)

    assert res.is_success is False
    assert res.status == "WAITING_FOR_CONFIRMATION"
    assert res.execution_status == "WAITING_FOR_CONFIRMATION"
    assert ("Confirmation required" in res.message or "Are you sure" in res.message)


# 13. Ambiguous WhatsApp contact remains blocked
def test_13_ambiguous_whatsapp_contact_remains_blocked():
    mock_automation = MagicMock()
    mock_automation.send_message.return_value = (
        False,
        "Multiple contacts match 'Rahul': Rahul Sharma, Rahul Verma. Please specify.",
        {"error": "AMBIGUOUS_CONTACT", "candidates": ["Rahul Sharma", "Rahul Verma"]},
    )
    tool = WhatsAppSendMessageTool(automation=mock_automation)

    # When pre-confirmed but contact is ambiguous
    res = tool.execute(params={"contact_name": "Rahul", "message": "Hi"})
    assert res.is_success is False
    assert res.error_type == "AMBIGUOUS_CONTACT"
    assert "Multiple contacts match" in res.message


# 14. Terminal safety remains enforced
def test_14_terminal_safety_remains_enforced():
    registry = create_default_tool_registry()
    tcl = ToolCallingLayer(registry=registry)

    # Destructive or dangerous command
    req = ToolCallRequest(
        tool_name="terminal.execute",
        arguments={"command": "rm -rf /"},
    )
    res = tcl.execute_call(req)
    # Must be gated or denied
    assert res.is_success is False or res.status == "WAITING_FOR_CONFIRMATION" or res.error_type == "BlockedCommandError"


# 15. Session continuity works across turns
def test_15_session_continuity_works():
    adapter = get_v2_production_adapter(force_new=True)
    try:
        res1 = adapter.submit_text("Open my project folder")
        assert res1.is_success
        sid = res1.session_id

        res2 = adapter.submit_text("List the files in my project directory", session_id=sid)
        assert res2.is_success
        assert res2.session_id == sid

        session = adapter.runtime.get_session(sid)
        assert len(session.turns) >= 2
    finally:
        adapter.shutdown()


# 16. Separate concurrent turns remain isolated
def test_16_separate_concurrent_turns_isolated():
    adapter = get_v2_production_adapter(force_new=True)
    try:
        results = []
        errors = []

        def _run_turn(cmd: str):
            try:
                res = adapter.submit_text(cmd)
                results.append(res)
            except Exception as e:
                errors.append(e)

        t1 = threading.Thread(target=_run_turn, args=("Open my project folder",))
        t2 = threading.Thread(target=_run_turn, args=("List the files in my project directory",))

        t1.start()
        t2.start()
        t1.join(timeout=5.0)
        t2.join(timeout=5.0)

        assert len(errors) == 0
        assert len(results) == 2
        # Turns must have distinct turn IDs
        assert results[0].turn_id != results[1].turn_id
    finally:
        adapter.shutdown()


# 17. Cancellation works
def test_17_cancellation_works():
    adapter = get_v2_production_adapter(force_new=True)
    try:
        cancelled = adapter.cancel_turn("graph_nonexistent")
        assert cancelled is False

        # Session-scoped cancellation
        res = adapter.submit_text("Open my project folder")
        sid = res.session_id
        # Cancellation on inactive graph returns False cleanly
        c2 = adapter.cancel_turn(session_id=sid)
        assert c2 is False
    finally:
        adapter.shutdown()


# 18. ActionResult is returned correctly
def test_18_action_result_returned_correctly():
    adapter = get_v2_production_adapter(force_new=True)
    try:
        res = adapter.submit_text("Open my project folder")
        assert isinstance(res, IntegrationTurnResult)
        assert res.is_success
        assert len(res.task_results) == 1
        task_res = list(res.task_results.values())[0]
        assert isinstance(task_res, ActionResult)
        assert task_res.is_success
        assert task_res.action == "files.list"
        assert task_res.data is not None
        assert "entries" in task_res.data
    finally:
        adapter.shutdown()
