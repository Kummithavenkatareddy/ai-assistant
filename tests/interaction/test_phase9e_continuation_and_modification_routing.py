"""
Phase 9E WP8: Semantic Task Continuation & Contextual Modification Routing Tests.
Covers:
- "keep going", "continue", "next step", "carry on", "go on"
- 0 active tasks -> clarification without fabricating tasks
- >1 ambiguous active tasks -> clarification instead of guessing
- terminal tasks excluded from continuation/modification target selection
- WAITING_FOR_APPROVAL -> never bypasses HITL approval gate
- "Actually, Chennai instead.", test_case_11, test_case_12, test_case_20 parity
- Ordinary chat & standalone tasks remain unhijacked
"""

from __future__ import annotations

from unittest.mock import patch

from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from contracts.agents.intent import IntentType
from contracts.task_state import CanonicalTaskState
from agents.main_agent import MainAgent, MainAgentContext
from interaction.input_pipeline import UnifiedInputPipeline
from interaction.routing.task_ownership import OwnershipDecision, get_task_ownership_resolver


def test_wp8_continuation_phrases_with_no_single_and_multiple_tasks(tmp_path):
    rt = build_runtime(isolated=True, db_path=str(tmp_path / "wp8_cont.db"))
    try:
        agent = MainAgent(task_store=rt.task_store)

        # 1. Zero active tasks -> ask clarification instead of fabricating task
        for phrase in ("keep going", "continue", "next step", "carry on"):
            dec = agent._classify_deterministic(
                phrase,
                MainAgentContext(user_text=phrase, session_id="s_none", active_tasks=[]),
            )
            assert dec is not None
            assert dec.intent_type == IntentType.CLARIFICATION_REQUIRED
            assert "no active task" in (dec.user_facing_clarification or "").lower()

        # 2. Only a COMPLETED terminal task -> must NOT continue completed task
        rt.task_store.create_canonical_task_once(
            CanonicalTaskState(task_id="t_done", goal="Open calc", session_id="s_term", status="COMPLETED")
        )
        dec_term = agent._classify_deterministic(
            "keep going",
            MainAgentContext(user_text="keep going", session_id="s_term", active_tasks=[]),
        )
        assert dec_term is not None
        assert dec_term.intent_type == IntentType.CLARIFICATION_REQUIRED

        # 3. Exactly one PAUSED active task -> deterministic CONTINUE -> resolves t_one
        rt.task_store.create_canonical_task_once(
            CanonicalTaskState(task_id="t_one", goal="Search buses", session_id="s_one", status="PAUSED")
        )
        for phrase in ("keep going", "continue", "next step"):
            dec_one = agent._classify_deterministic(
                phrase,
                MainAgentContext(user_text=phrase, session_id="s_one", active_tasks=[]),
            )
            assert dec_one is not None
            assert dec_one.intent_type == IntentType.TASK_CONTROL
            assert dec_one.metadata.get("control_action") == "CONTINUE"
            assert dec_one.target_task_id == "t_one"

        # 4. Multiple active tasks -> CLARIFICATION_REQUIRED (test_case_11/12 parity: never guess!)
        rt.task_store.create_canonical_task_once(
            CanonicalTaskState(task_id="t_a", goal="Search buses", session_id="s_multi", status="PAUSED")
        )
        rt.task_store.create_canonical_task_once(
            CanonicalTaskState(task_id="t_b", goal="Check weather", session_id="s_multi", status="PAUSED")
        )
        dec_multi = agent._classify_deterministic(
            "keep going",
            MainAgentContext(user_text="keep going", session_id="s_multi", active_tasks=[]),
        )
        assert dec_multi is not None
        assert dec_multi.intent_type == IntentType.CLARIFICATION_REQUIRED
        assert set(dec_multi.metadata.get("candidate_task_ids") or []) == {"t_a", "t_b"}
    finally:
        shutdown(rt)


def test_wp8_task_ownership_resolver_continuation_and_terminal_exclusion():
    resolver = get_task_ownership_resolver()

    class _Cand:
        def __init__(self, task_id, status, goal, session_id="s1"):
            self.task_id = task_id
            self.goal_id = task_id
            self.status = status
            self.current_state = status
            self.objective = goal
            self.original_request = goal
            self.session_id = session_id

    # Terminal excluded
    res_none = resolver.resolve_ownership("keep going", [_Cand("t1", "COMPLETED", "Done")], session_id="s1")
    assert res_none.decision == OwnershipDecision.NO_MATCH

    # Single active -> CONTINUE_TASK
    res_one = resolver.resolve_ownership("next step", [_Cand("t2", "PAUSED", "Search buses")], session_id="s1")
    assert res_one.decision == OwnershipDecision.CONTINUE_TASK
    assert res_one.target_task_id == "t2"

    # Two active -> CLARIFICATION_REQUIRED
    res_two = resolver.resolve_ownership(
        "keep going",
        [_Cand("t2", "PAUSED", "Search buses"), _Cand("t3", "RUNNING", "Play music")],
        session_id="s1",
    )
    assert res_two.decision == OwnershipDecision.CLARIFICATION_REQUIRED
    assert set(res_two.candidate_task_ids) == {"t2", "t3"}


def test_wp8_contextual_modification_and_test_case_20_non_hijacking(tmp_path):
    rt = build_runtime(isolated=True, db_path=str(tmp_path / "wp8_mod.db"))
    try:
        agent = MainAgent(task_store=rt.task_store)
        rt.task_store.create_canonical_task_once(
            CanonicalTaskState(
                task_id="t_bus_1",
                goal="Search buses from Bengaluru to Hyderabad",
                session_id="s_mod",
                status="PAUSED",
                active_plan_id="plan_t_bus_1_v1",
                active_plan_version=1,
            )
        )
        rt.task_store.save_task_plan(
            "plan_t_bus_1_v1",
            "t_bus_1",
            1,
            {
                "graph_id": "plan_t_bus_1_v1",
                "tasks": [
                    {
                        "task_id": "t_bus_1:v1:s1",
                        "step_id": "s1",
                        "parent_task_id": "t_bus_1",
                        "goal": "Search buses Bengaluru to Hyderabad",
                        "tool_name": "browser.search_buses",
                        "tool_arguments": {"origin": "Bengaluru", "destination": "Hyderabad"},
                        "dependencies": [],
                        "input_context": {},
                        "required_resources": [],
                        "timeout": 30.0,
                    }
                ],
            },
            status="VALIDATED",
        )

        # Natural contextual modification phrases
        for mod_text in (
            "Actually, Chennai instead.",
            "From Mysuru instead of Bengaluru",
            "Use redbus instead",
            "Change the destination to Pune",
        ):
            dec = agent._classify_deterministic(
                mod_text,
                MainAgentContext(user_text=mod_text, session_id="s_mod", active_tasks=[]),
            )
            assert dec is not None, f"Expected deterministic modification for {mod_text!r}"
            assert dec.intent_type == IntentType.TASK_MODIFICATION
            assert dec.target_task_id == "t_bus_1"

        # Chat & unrelated queries are NOT hijacked as modifications even when active task exists
        for chat_text in ("What is dependency injection?", "Tell me a joke", "Hello Sam"):
            dec_chat = agent._classify_deterministic(
                chat_text,
                MainAgentContext(user_text=chat_text, session_id="s_mod", active_tasks=[]),
            )
            assert dec_chat is not None
            assert dec_chat.intent_type == IntentType.CHAT

        # Pipeline end-to-end contextual modification on s_mod creates plan v2 with updated destination!
        pipeline = UnifiedInputPipeline(
            orchestrator=rt.orchestrator,
            main_agent=agent,
            task_store=rt.task_store,
            approval_manager=rt.approval_manager,
        )
        pipeline.submit("TEXT", "Actually, Chennai instead.", metadata={"session_id": "s_mod"})
        v2 = rt.task_store.get_active_task_plan("t_bus_1")
        assert v2 is not None
        assert v2["version"] == 2
        assert v2["plan_data"]["tasks"][0]["tool_arguments"]["destination"] == "Chennai"
    finally:
        shutdown(rt)


def test_wp8_pipeline_continue_respects_waiting_for_approval_and_resumes_paused(tmp_path):
    rt = build_runtime(isolated=True, db_path=str(tmp_path / "wp8_pipe.db"))
    try:
        agent = MainAgent(task_store=rt.task_store)
        pipeline = UnifiedInputPipeline(
            orchestrator=rt.orchestrator,
            main_agent=agent,
            task_store=rt.task_store,
            approval_manager=rt.approval_manager,
        )

        # Case 1: Task WAITING_FOR_APPROVAL with PENDING approval -> 'keep going' MUST NOT bypass approval!
        rt.task_store.create_canonical_task_once(
            CanonicalTaskState(task_id="t_app_p", goal="Send WhatsApp", session_id="s_p1", status="WAITING_FOR_APPROVAL")
        )
        rt.approval_manager.create_pending_approval(
            task_id="t_app_p:v1:s1",
            session_id="s_p1",
            turn_id="turn_p1",
            agent_identity="executor",
            tool_name="whatsapp.send_message",
            operation="send_message",
            canonical_resource_id="res_ali",
            arguments={"recipient": "Ali", "message": "Hi"},
            human_preview_text="Confirm message",
            parent_task_id="t_app_p",
            plan_id="plan_t_app_p_v1",
            plan_version="1",
            step_id="s1",
        )
        pipeline.submit("TEXT", "keep going", metadata={"session_id": "s_p1"})
        assert rt.task_store.get_canonical_task("t_app_p").status == "WAITING_FOR_APPROVAL"
        last_rec = pipeline.get_last_routing_decision("s_p1")
        assert last_rec is not None

        # Case 2: PAUSED task -> 'continue' resumes CLEANLY!
        rt.task_store.create_canonical_task_once(
            CanonicalTaskState(
                task_id="t_pause_p",
                goal="Check weather in Bengaluru",
                session_id="s_p2",
                status="PAUSED",
                active_plan_id="plan_t_pause_p_v1",
                active_plan_version=1,
            )
        )
        rt.task_store.save_task_plan(
            "plan_t_pause_p_v1",
            "t_pause_p",
            1,
            {
                "graph_id": "plan_t_pause_p_v1",
                "tasks": [
                    {
                        "task_id": "t_pause_p:v1:s1",
                        "step_id": "s1",
                        "parent_task_id": "t_pause_p",
                        "goal": "Weather",
                        "tool_name": "weather.query",
                        "tool_arguments": {"location": "Bengaluru"},
                        "dependencies": [],
                        "input_context": {"parent_task_id": "t_pause_p", "plan_id": "plan_t_pause_p_v1", "plan_version": "1", "step_id": "s1"},
                        "required_resources": [],
                        "timeout": 30.0,
                    }
                ],
            },
            status="VALIDATED",
        )
        from contracts.action_result import ActionResult
        from contracts.schemas import PermissionLevel, ToolSchema
        from execution.tools.base import BaseTool

        class _FakeWeatherTool(BaseTool):
            def __init__(self):
                super().__init__(
                    name="weather.query",
                    description="Fake weather",
                    input_schema=ToolSchema(name="weather.query", description="Weather", parameters={}),
                    permission_level=PermissionLevel.READ_ONLY,
                    has_verification=True,
                )

            def _do_execute(self, params, context=None, cancellation_token=None):
                return ActionResult(success=True, action="weather.query", data={"forecast": "24C Clear"}, verified=True, verification_status="VERIFIED")

            def verify(self, params, result):
                result.verified = True
                return result

        rt.scheduler.tool_calling_layer.registry.register(_FakeWeatherTool(), overwrite=True)
        pipeline.submit("TEXT", "continue", metadata={"session_id": "s_p2"})
        assert rt.task_store.get_canonical_task("t_pause_p").status in ("RUNNING", "COMPLETED")
    finally:
        shutdown(rt)
