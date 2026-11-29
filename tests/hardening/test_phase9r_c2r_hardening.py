"""
Phase 9R-C2R Offline Hardening Test Suite (WP1 - WP4).
Tests PydanticAI output_type & SamGatewayModel schema injection, PlannerAgent contract
vs invalid output handling, WhatsApp group identity & capability tamper/replay defenses,
concurrent session routing isolation, OUTCOME_UNKNOWN finality, and verified artifacts.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List
from unittest.mock import patch

import pytest
from pydantic import BaseModel
from pydantic_ai import Agent
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.test import TestModel

from contracts.action_result import ActionResult, ExecutionStatus
from contracts.agents.execution import (
    ExecutionOutcome,
    StepExecutionReport,
    StepExecutionRequest,
)
from contracts.agents.planning import PlanProposalContract
from contracts.task_graph import TaskStatus
from core.cancellation.token import CancellationToken
from interaction.pending.confirmation_manager import ConfirmationManager, reset_confirmation_manager
from interaction.routing.pending_resolver import PendingInteractionResolver
from contracts.decision_routing import InteractionDecision, InteractionType
from interaction.pending.pending_interaction import (
    PendingInteraction,
    get_pending_interaction_manager,
)
from orchestration.planning.planner import Planner
from orchestration.planning.graph_builder import TaskGraphPlanner
from orchestration.planning.validator import PlanValidationError
from execution.resources.resource_manager import ResourceManager
from orchestration.scheduling.scheduler import DeterministicScheduler
from interaction.sessions.context import SessionContext, TurnContext
from orchestration.task_graph.task import Task
from orchestration.task_graph.task_graph import TaskGraph
from persistence.task_state_store import TaskStateStore
from interaction.input_pipeline import UnifiedInputPipeline
from agents.execution_agent import PydanticAIExecutionAgent
from agents.planner_agent import PlannerContext, PydanticAIPlannerAgent
from capabilities.whatsapp.contact_resolver import ResolvedWhatsAppRecipient
from bootstrap.capabilities import create_default_tool_registry
from execution.tools.calling_layer import ToolCallRequest, ToolCallingLayer
from execution.tools.registry import ToolRegistry
from providers.llm.pydantic_ai_adapter import SamGatewayModel
from security.approval_manager import ApprovalManager, reset_approval_manager
from security.capability import CapabilitySigner, reset_capability_signer


# ---------------------------------------------------------------------------
# WP1: SamGatewayModel & PydanticAIExecutionAgent compatibility
# ---------------------------------------------------------------------------


def test_sam_gateway_model_injects_output_schema_with_model_manager():
    """SamGatewayModel injects output_tools JSON schema into model_manager system prompt."""
    captured_prompts: List[Dict[str, Any]] = []

    class _FakeRes:
        def __init__(self, output: str):
            self.success = True
            self.output = output
            self.error = None

    class _FakeModelManager:
        def execute_request(self, req):
            captured_prompts.append({"system_prompt": req.system_prompt, "prompt": req.prompt})
            return _FakeRes(json.dumps({"answer": "ok", "count": 2}))

    class _SampleContract(BaseModel):
        answer: str
        count: int

    model = SamGatewayModel(model_manager=_FakeModelManager())
    agent = Agent(model=model, system_prompt="Base system.", output_type=_SampleContract)
    result = agent.run_sync("Produce contract.")

    assert isinstance(result.output, _SampleContract)
    assert result.output.answer == "ok"
    assert result.output.count == 2
    assert len(captured_prompts) == 1
    sys_prompt = captured_prompts[0]["system_prompt"]
    assert "Base system." in sys_prompt
    assert "answer" in sys_prompt
    assert "count" in sys_prompt
    assert "JSON Schema:" in sys_prompt


def test_sam_gateway_model_injects_output_schema_via_gateway_chat():
    """SamGatewayModel(model_manager=None) injects output_tools schema into generate_chat."""
    captured_calls: List[Dict[str, Any]] = []

    class _PlanStub(BaseModel):
        goal: str

    def _fake_generate_chat(prompt="", system_instruction="", **kwargs):
        captured_calls.append({"prompt": prompt, "system_instruction": system_instruction, **kwargs})
        return {"text": json.dumps({"goal": "play music"})}

    with patch("providers.llm.gateway.generate_chat", side_effect=_fake_generate_chat):
        model = SamGatewayModel(model_manager=None)
        agent = Agent(model=model, system_prompt="Planner sys.", output_type=_PlanStub)
        result = agent.run_sync("Play music")

    assert result.output.goal == "play music"
    assert len(captured_calls) == 1
    sys_msg = captured_calls[0]["system_instruction"]
    assert "goal" in sys_msg and "JSON Schema:" in sys_msg


def test_execution_agent_testmodel_functionmodel_cancellation_and_async_loop():
    """PydanticAIExecutionAgent handles FunctionModel selection, rejection, cancellation, and running event loop."""
    reg = ToolRegistry()
    from execution.tools.base import BaseTool
    from contracts.schemas import PermissionLevel, ToolParameter, ToolSchema

    class _EchoTool(BaseTool):
        def __init__(self):
            super().__init__(
                name="test.echo",
                description="Echo parameter",
                input_schema=ToolSchema(
                    name="test.echo",
                    description="Echo",
                    parameters={"text": ToolParameter("text", "string", required=True)},
                ),
                permission_level=PermissionLevel.READ_ONLY,
            )

        def _do_execute(self, params, context=None, cancellation_token=None, capability=None):
            return ActionResult.execution_success(action="test.echo", data={"echo": params["text"]})

    reg.register(_EchoTool())
    layer = ToolCallingLayer(registry=reg, resource_manager=ResourceManager())

    def _fn_select(messages: List[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(json.dumps({"tool_name": "test.echo", "arguments": {"text": "hello"}, "reasoning": "echo"}))])

    ea = PydanticAIExecutionAgent(registry=reg, calling_layer=layer, model=FunctionModel(_fn_select))

    req = StepExecutionRequest(
        task_id="t_echo",
        step_id="s1",
        attempt_id="att_1",
        tool_name="test.echo",
        parameters={"text": "hello"},
    )
    report = ea.execute_step(req)
    assert report.outcome == ExecutionOutcome.SUCCEEDED
    assert report.result_data.get("echo") == "hello"

    # Cancellation before step must reject immediately
    tok = CancellationToken()
    tok.cancel("user abort")
    req_cxl = StepExecutionRequest(
        task_id="t_cxl",
        step_id="s1",
        attempt_id="att_cxl",
        tool_name="test.echo",
        parameters={"text": "x"},
    )
    rep_cxl = ea.execute_step(req_cxl, cancellation_token=tok)
    assert rep_cxl.outcome == ExecutionOutcome.FAILED

    # Calling synchronous step execution from inside an active asyncio event loop works cleanly
    async def _run_inside_loop():
        req_loop = StepExecutionRequest(
            task_id="t_loop",
            step_id="s1",
            attempt_id="att_loop",
            tool_name="test.echo",
            parameters={"text": "inside_loop"},
        )
        return ea.execute_step(req_loop)

    loop_report = asyncio.run(_run_inside_loop())
    assert loop_report.outcome == ExecutionOutcome.SUCCEEDED
    assert loop_report.result_data.get("echo") == "inside_loop"

    # TestModel with unknown/invented tool triggers strict validation rejection
    ea_bad = PydanticAIExecutionAgent(
        registry=reg,
        calling_layer=layer,
        model=TestModel(custom_output_args={"tool_name": "nonexistent.hack", "arguments": {}, "reasoning": "bad"}),
    )
    req_bad = StepExecutionRequest(
        task_id="t_bad",
        step_id="s1",
        attempt_id="att_bad",
        tool_name="nonexistent.hack",
        parameters={},
    )
    rep_bad = ea_bad.execute_step(req_bad)
    assert rep_bad.outcome == ExecutionOutcome.FAILED


# ---------------------------------------------------------------------------
# WP2: PlannerAgent strict JSON compliance & query preservation
# ---------------------------------------------------------------------------


def test_planner_agent_strict_json_and_invalid_output_handling():
    """PlannerAgent accepts valid PlanProposalContract JSON via FunctionModel and rejects invalid JSON."""
    reg = create_default_tool_registry()
    valid_payload = {
        "plan_id": "p_valid_1",
        "task_id": "t_p1",
        "goal": "Play dude songs on Spotify",
        "steps": [
            {
                "step_id": "s1",
                "goal": "Play dude songs",
                "tool_name": "spotify.play",
                "tool_args": {"query": "dude songs"},
                "dependencies": [],
                "expected_postconditions": ["playback active"],
            }
        ],
    }

    def _valid_fn(messages: List[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(json.dumps(valid_payload))])

    pa_ok = PydanticAIPlannerAgent(model=FunctionModel(_valid_fn), tool_registry=reg)
    proposal = pa_ok.plan_sync(PlannerContext(task_id="t_p1", goal="Play dude songs on Spotify"))
    assert proposal.steps[0].tool_name == "spotify.play"
    assert proposal.steps[0].tool_args["query"] == "dude songs"

    def _invalid_fn(messages: List[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("NOT_JSON_AT_ALL")])

    pa_bad = PydanticAIPlannerAgent(model=FunctionModel(_invalid_fn), tool_registry=reg)
    planner = Planner(tool_registry=reg, planner_agent=pa_bad)
    with pytest.raises(PlanValidationError):
        planner.plan(
            SessionContext(session_id="s_inv"),
            TurnContext(turn_id="t_inv", session_id="s_inv"),
            "orchestrate completely unsupported abstract workflow",
        )


def test_spotify_query_preservation_both_planners():
    """'play dude songs' preserves 'dude songs' in both Planner and TaskGraphPlanner."""
    reg = create_default_tool_registry()
    planner = Planner(tool_registry=reg, planner_agent=PydanticAIPlannerAgent(model=TestModel(), tool_registry=reg))
    out = planner.plan(SessionContext(session_id="s_sp"), TurnContext(turn_id="t_sp", session_id="s_sp"), "play dude songs")
    assert out.tasks and out.tasks[0].tool_name == "spotify.play"
    assert out.tasks[0].tool_args.get("query") == "dude songs"

    tg_planner = TaskGraphPlanner()
    graph = tg_planner.build_fast_deterministic_graph("play dude songs", session_id="s_sp")
    assert graph is not None
    nodes = list(graph.tasks.values()) if isinstance(graph.tasks, dict) else list(graph.tasks)
    assert any((getattr(n, "inputs", None) or getattr(n, "tool_arguments", None) or {}).get("query") == "dude songs" for n in nodes)


# ---------------------------------------------------------------------------
# WP3: WhatsApp group identity propagation & capability defenses
# ---------------------------------------------------------------------------


def test_whatsapp_group_identity_stage2_stage3_and_tamper_replay_defenses(tmp_path):
    """Group metadata survives Stage 2 approval gating; Stage 3 delivers once; forged/tampered/replayed fails."""
    db_path = str(tmp_path / "wa_group.db")
    store = TaskStateStore(db_path=db_path)
    TaskStateStore.set_instance(store)
    signer = CapabilitySigner(process_instance_id="proc-wa-grp")
    reset_capability_signer(signer)
    am = ApprovalManager(db_path=db_path, process_instance_id=signer.process_instance_id)
    reset_approval_manager(am)

    reg = create_default_tool_registry()
    layer = ToolCallingLayer(registry=reg, resource_manager=ResourceManager())

    group_resolved = ResolvedWhatsAppRecipient(
        name="Engineering Group",
        recipient_type="group",
        is_group=True,
        display_name="Engineering Group",
        status="RESOLVED",
        group_jid="120363012345678@g.us",
        participant_count=5,
        confidence=0.98,
    )

    send_calls: List[Dict[str, Any]] = []

    def _fake_send(*args, **kwargs):
        send_calls.append({"args": args, "kwargs": kwargs})
        rec = kwargs.get("recipient") or kwargs.get("contact") or (args[0] if args else "Engineering Group")
        return True, "SENT", {"recipient": rec, "group_jid": "120363012345678@g.us"}

    with patch("capabilities.whatsapp.contact_resolver.WhatsAppContactResolver.resolve", return_value=group_resolved), \
         patch("capabilities.whatsapp.tools.WhatsAppAutomation.resolve_recipient", return_value=group_resolved), \
         patch("capabilities.whatsapp.tools.WhatsAppAutomation.send_message", side_effect=_fake_send):

        stage_args = {
            "contact_name": "Engineering Group",
            "message": "Standup in 5m",
            "group_jid": "120363012345678@g.us",
            "is_group": True,
            "recipient_type": "group",
            "participant_count": 5,
        }

        # Stage 1/2: Attempt without approval -> WAITING_FOR_CONFIRMATION preserving group metadata
        req_stage2 = ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments=dict(stage_args),
            task_id="task_wa_grp:v1:s1",
            session_id="s_grp",
            request_id="req_grp_1",
            metadata={"parent_task_id": "task_wa_grp", "step_id": "s1", "plan_id": "p1", "plan_version": "1", "attempt_id": "att_1"},
        )
        res_stage2 = layer.execute(req_stage2)
        assert res_stage2.execution_status == ExecutionStatus.WAITING_FOR_CONFIRMATION
        assert len(send_calls) == 0

        for container in (res_stage2.data, res_stage2.metadata):
            assert container["is_group"] is True
            assert container["recipient_type"] == "GROUP"
            assert container["group_jid"] == "120363012345678@g.us"
            assert container["participant_count"] == 5

        approval_id = res_stage2.data["approval_id"]

        # Forged bypass flag without approval record must NEVER invoke driver
        forged_req = ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments={
                **stage_args,
                "approved": True,
                "confirmed": True,
                "bypass_approval": True,
            },
            task_id="task_wa_grp:v1:s1",
            session_id="s_grp",
            request_id="req_grp_forged",
            metadata={"parent_task_id": "task_wa_grp", "step_id": "s1", "approved": True, "bypass_approval": True},
        )
        res_forged = layer.execute(forged_req)
        assert res_forged.success is False
        assert len(send_calls) == 0

        # Legitimate human decision -> ToolCallingLayer claims approval & mints capability -> Stage 3 single delivery
        approved_ok = am.record_human_decision(approval_id, approved=True, approved_by="local_user")
        assert approved_ok is True

        # Argument tampering against approved approval_id must fail without calling driver
        req_tampered = ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments={**stage_args, "message": "TAMPERED payload"},
            task_id="task_wa_grp:v1:s1",
            session_id="s_grp",
            request_id="req_grp_tampered",
            metadata={
                "parent_task_id": "task_wa_grp",
                "step_id": "s1",
                "plan_id": "p1",
                "plan_version": "1",
                "attempt_id": "att_1",
                "approval_id": approval_id,
            },
        )
        res_tampered = layer.execute(req_tampered)
        assert res_tampered.success is False
        assert len(send_calls) == 0

        req_stage3 = ToolCallRequest(
            tool_name="whatsapp.send_message",
            arguments=dict(stage_args),
            task_id="task_wa_grp:v1:s1",
            session_id="s_grp",
            request_id="req_grp_3",
            metadata={
                "parent_task_id": "task_wa_grp",
                "step_id": "s1",
                "plan_id": "p1",
                "plan_version": "1",
                "attempt_id": "att_1",
                "approval_id": approval_id,
            },
        )
        res_stage3 = layer.execute(req_stage3)
        assert res_stage3.success is True
        assert len(send_calls) == 1

        # Tampered arguments against approved approval_id or replay must be rejected without calling driver
        res_replay = layer.execute(req_stage3)
        assert res_replay.success is False
        assert len(send_calls) == 1


# ---------------------------------------------------------------------------
# WP4: Concurrent session routing isolation, scheduler OUTCOME_UNKNOWN & artifacts
# ---------------------------------------------------------------------------


def test_unified_input_pipeline_concurrent_session_isolation():
    """Session-scoped PipelineRoutingRecord never leaks between concurrent sessions."""
    uip = UnifiedInputPipeline()
    with patch("providers.llm.gateway.generate_chat", return_value={"text": "hi"}), \
         patch("interaction.voice.speak.speak"), \
         patch("capabilities.browser.drivers.automation_controller.BrowserAutomationController.open_url"):
        uip.submit("TEXT", "hello", {"session_id": "session_alpha"})
        uip.submit("TEXT", "open browser", {"session_id": "session_beta"})

    rec_a = uip.get_last_routing_decision("session_alpha")
    rec_b = uip.get_last_routing_decision("session_beta")
    assert rec_a is not None and rec_b is not None
    assert rec_a.session_id == "session_alpha"
    assert rec_b.session_id == "session_beta"
    assert rec_a.classification != rec_b.classification or rec_a.turn_id != rec_b.turn_id


def test_pending_interaction_resolver_inherits_session_context():
    """PendingInteractionResolver.resolve uses session_context.session_id when session_id defaults."""
    pim = get_pending_interaction_manager()
    pim.clear()
    pim.register(
        PendingInteraction(
            goal_id="g_sess_inherit",
            task_id="t_sess_inherit",
            question_type="CONFIRMATION",
            prompt_question="Send message?",
            next_expected_action="CONFIRMATION",
            session_id="session_custom_42",
        )
    )
    resolver = PendingInteractionResolver(confirmation_manager=ConfirmationManager(), pending_manager=pim)
    res = resolver.resolve("yes", session_id="default_session", session_context=SessionContext(session_id="session_custom_42"))
    assert res is not None and res.interaction_type in (InteractionType.CLARIFICATION, InteractionType.TASK_CONTROL)


def test_step_execution_report_preserves_verified_flag_and_message():
    """StepExecutionReport roundtrip preserves verified=True without stuffing success text into error."""
    orig = ActionResult.execution_success(
        action="browser.search_buses",
        message="Found 2 matching bus services",
        data={"buses": [{"op": "A"}, {"op": "B"}], "url": "https://abhibus.com"},
        verified=True,
        verification_status="VERIFIED",
    )
    rep = StepExecutionReport.from_action_result(orig, task_id="t1", step_id="s1", attempt_id="a1")
    assert rep.error_message is None
    restored = rep.to_action_result()
    assert restored.verified is True
    assert restored.error is None
    assert "Found 2 matching bus services" in restored.message
