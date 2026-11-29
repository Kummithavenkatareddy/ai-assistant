"""
Tests for Phase 4: Context Engineering + Prompt Builder.
tests/architecture/test_context_and_prompt_builder.py

Validates:
1. ContextAssembler builds bounded context composed of all 9 explicit components:
   - GoalContext
   - TaskStateContext
   - ConversationContext
   - ObservationContext
   - RelevantMemoryContext
   - UserPreferenceContext
   - ToolCapabilityContext
   - ConstraintContext
   - RecoveryContext
2. Context explicitly distinguishes 5 epistemic categories:
   - verified facts
   - observed facts
   - inferred facts
   - historical memory
   - proposed actions
3. Historical memory is never treated as current browser/desktop state.
4. Observation-scoped IDs (obs_{id}_*) are mandatory for interactive elements.
5. Rebuilding context after task state and observation change produces updated context.
6. The previous action does not automatically remain valid after page/state changes;
   stale element IDs are strictly rejected.
7. PromptBuilder asks: "Given the current verified state, what is the next valid action?"
   and does not ask the LLM to solve the entire task again.
8. Strict JSON output validation rejects malformed outputs, missing fields, and stale IDs.
9. Telemetry logging reports category sizes and token estimates without logging sensitive raw data.
10. Strict bounding prevents context window bloat.
"""

import json
import pytest
from typing import Dict, Any

from contracts.task_state import CanonicalTaskState, TaskStateEnum
from contracts.context import (
    GoalContext,
    TaskStateContext,
    ConversationContext,
    ObservationContext,
    RelevantMemoryContext,
    UserPreferenceContext,
    ToolCapabilityContext,
    ConstraintContext,
    RecoveryContext,
    DecisionContext,
    DecisionOutput,
)
from interaction.context.assembler import ContextAssembler, _scope_element_id
from core.prompt_builder import PromptBuilder
from memory.layered_memory_manager import MemoryContextBundle
from memory.memory_layers import (
    SemanticMemoryRecord,
    EpisodicMemoryRecord,
    UserPreferenceMemoryRecord,
)


def _create_sample_task_state(status: str = TaskStateEnum.RUNNING.value) -> CanonicalTaskState:
    return CanonicalTaskState(
        task_id="task_bus_101",
        session_id="sess_abc_1",
        conversation_id="conv_main",
        goal="Book a bus ticket from Bangalore to Hyderabad",
        intent="book_bus",
        status=status,
        current_state="SEARCH_RESULTS",
        current_milestone="SELECT_BUS",
        variables={
            "source": "Bangalore",
            "destination": "Hyderabad",
            "date": "2026-10-15",
            "secret_token": "super_secret_password_123",
        },
        checkpoints=[{"milestone": "SEARCH_FILLED", "summary": "Search parameters entered", "verified": True}],
        verified_artifacts=[{"type": "route_id", "value": "BLR_HYD_404"}],
        active_agent="browser_agent",
        active_tool="browser_click",
        retry_count=0,
    )


class TestContextAssembler:
    """Tests for ContextAssembler composition, scoping, and bounds."""

    def test_assembler_composes_all_nine_context_layers(self):
        assembler = ContextAssembler()
        task_state = _create_sample_task_state()

        obs = {
            "observation_id": "obs_101",
            "url": "https://travel.example.com/search",
            "title": "Bus Search Results",
            "page_type": "search_results",
            "visible_text_summary": "Available buses: Express at 21:00, Sleeper at 22:30",
            "interactive_elements": [
                {"id": "btn_select_1", "role": "button", "name": "Select Bus 21:00"},
                {"id": "btn_select_2", "role": "button", "name": "Select Bus 22:30"},
            ],
            "selected_values": {"sort": "departure_time"},
            "errors": [],
        }

        memory_bundle = MemoryContextBundle(
            semantic_memories=[
                SemanticMemoryRecord(
                    record_id="sem_1",
                    concept="Bangalore Boarding",
                    category="travel",
                    content="Bangalore Majestic is the central boarding point",
                    confidence=0.9,
                )
            ],
            episodic_memories=[
                EpisodicMemoryRecord(
                    episode_id="ep_1",
                    task_type="bus_booking",
                    goal="Book bus Bangalore to Hyderabad",
                    summary="Booked bus successfully via portal",
                    successful_strategy="Selected sleeper coach and paid via UPI",
                    outcome="SUCCESS",
                    lessons_learned="Always choose sleeper for overnight journey",
                )
            ],
            user_preferences=[
                UserPreferenceMemoryRecord(
                    preference_id="pref_1",
                    category="travel",
                    key="seat_type",
                    value="sleeper",
                )
            ],
        )

        history = [
            {"role": "user", "content": "Book a bus from Bangalore to Hyderabad"},
            {"role": "assistant", "content": "Searching for buses on October 15."},
        ]

        tools = [
            {"name": "click", "description": "Click element by ID"},
            {"name": "fill", "description": "Fill input field"},
            {"name": "wait", "description": "Wait for DOM load"},
            {"name": "complete", "description": "Mark task complete"},
            {"name": "request_user", "description": "Ask human for assistance"},
        ]

        context = assembler.assemble(
            task_state=task_state,
            observation=obs,
            memory_bundle=memory_bundle,
            conversation_history=history,
            available_tools=tools,
            inferred_facts=["User prefers sleeper buses based on previous trips."],
            constraints=["Price must be under 1500 INR"],
            safety_rules=["Never click payment button without explicit user approval"],
            decision_cycle=2,
        )

        # 1. GoalContext
        assert isinstance(context.goal_context, GoalContext)
        assert context.goal_context.root_goal == "Book a bus ticket from Bangalore to Hyderabad"
        assert context.goal_context.current_milestone == "SELECT_BUS"
        assert "SEARCH_FILLED" in context.goal_context.completed_milestones

        # 2. TaskStateContext
        assert isinstance(context.task_state_context, TaskStateContext)
        assert context.task_state_context.task_id == "task_bus_101"
        assert context.task_state_context.status == TaskStateEnum.RUNNING.value
        assert context.task_state_context.variables["source"] == "Bangalore"

        # 3. ConversationContext
        assert isinstance(context.conversation_context, ConversationContext)
        assert len(context.conversation_context.recent_turns) == 2
        assert context.conversation_context.recent_turns[0]["role"] == "user"

        # 4. ObservationContext
        assert isinstance(context.observation_context, ObservationContext)
        assert context.observation_context.observation_id == "obs_101"
        assert len(context.observation_context.candidate_elements) == 2

        # 5. RelevantMemoryContext
        assert isinstance(context.relevant_memory_context, RelevantMemoryContext)
        assert len(context.relevant_memory_context.semantic_memories) == 1
        assert len(context.relevant_memory_context.episodic_memories) == 1
        assert "HISTORICAL MEMORY ONLY" in context.relevant_memory_context.historical_disclaimer

        # 6. UserPreferenceContext
        assert isinstance(context.user_preference_context, UserPreferenceContext)
        assert context.user_preference_context.preferences.get("seat_type") == "sleeper"

        # 7. ToolCapabilityContext
        assert isinstance(context.tool_capability_context, ToolCapabilityContext)
        assert "click" in context.tool_capability_context.get_tool_names()
        assert "fill" in context.tool_capability_context.get_tool_names()

        # 8. ConstraintContext
        assert isinstance(context.constraint_context, ConstraintContext)
        assert "Price must be under 1500 INR" in context.constraint_context.constraints
        assert len(context.constraint_context.safety_rules) > 0

        # 9. RecoveryContext
        assert isinstance(context.recovery_context, RecoveryContext)
        assert context.recovery_context.in_recovery is False

    def test_observation_scoped_ids_are_mandatory(self):
        assembler = ContextAssembler()
        task_state = _create_sample_task_state()

        obs = {
            "observation_id": "obs_202",
            "url": "https://travel.example.com",
            "title": "Home",
            "candidate_elements": [
                {"id": "source_input", "role": "textbox", "name": "Source"},
                {"id": "obs_202_dest_input", "role": "textbox", "name": "Destination"},
                {"id": "submit button", "role": "button", "name": "Search"},
            ],
        }

        context = assembler.assemble(task_state=task_state, observation=obs)
        elements = context.observation_context.candidate_elements

        # Element 1: "source_input" without prefix must be scoped to "obs_202_source_input"
        assert elements[0]["id"] == "obs_202_source_input"

        # Element 2: Already prefixed with "obs_202_" must not be double prefixed
        assert elements[1]["id"] == "obs_202_dest_input"

        # Element 3: "submit button" must be sanitized and scoped to "obs_202_submit_button"
        assert elements[2]["id"] == "obs_202_submit_button"

        for el in elements:
            assert el["id"].startswith("obs_202_")

    def test_context_rebuild_after_task_state_change(self):
        assembler = ContextAssembler()
        task_state = _create_sample_task_state(status=TaskStateEnum.PLANNING.value)

        # Initial context: PLANNING
        ctx1 = assembler.assemble(task_state=task_state, decision_cycle=1)
        assert ctx1.task_state_context.status == TaskStateEnum.PLANNING.value
        assert len(ctx1.task_state_context.checkpoints) == 1

        # Simulate state transition: Task moves to RUNNING, new checkpoint added
        task_state.status = TaskStateEnum.RUNNING.value
        task_state.current_state = TaskStateEnum.RUNNING.value
        task_state.add_checkpoint(milestone="BUS_SELECTED", summary="User picked bus 101")
        task_state.current_milestone = "PAYMENT"

        ctx2 = assembler.assemble(task_state=task_state, decision_cycle=2)
        assert ctx2.task_state_context.status == TaskStateEnum.RUNNING.value
        assert len(ctx2.task_state_context.checkpoints) == 2
        assert ctx2.goal_context.current_milestone == "PAYMENT"
        assert "BUS_SELECTED" in ctx2.goal_context.completed_milestones

    def test_context_rebuild_after_observation_change(self):
        assembler = ContextAssembler()
        task_state = _create_sample_task_state()

        # Step 1: Page is Search Form (obs_step_1)
        obs1 = {
            "observation_id": "obs_step_1",
            "url": "https://travel.example.com",
            "title": "Search Form",
            "candidate_elements": [
                {"id": "src_box", "role": "textbox"},
                {"id": "search_btn", "role": "button"},
            ],
        }
        ctx1 = assembler.assemble(task_state=task_state, observation=obs1, decision_cycle=1)
        valid_ids_1 = ctx1.observation_context.get_valid_element_ids()
        assert "obs_step_1_src_box" in valid_ids_1
        assert "obs_step_1_search_btn" in valid_ids_1

        # Step 2: Page navigated to Search Results (obs_step_2)
        obs2 = {
            "observation_id": "obs_step_2",
            "url": "https://travel.example.com/results",
            "title": "Results List",
            "candidate_elements": [
                {"id": "bus_card_101", "role": "card"},
                {"id": "filter_sleeper", "role": "checkbox"},
            ],
        }
        ctx2 = assembler.assemble(task_state=task_state, observation=obs2, decision_cycle=2)
        valid_ids_2 = ctx2.observation_context.get_valid_element_ids()

        # Crucial invariant: Old element IDs do not exist in the new context
        assert "obs_step_1_src_box" not in valid_ids_2
        assert "obs_step_1_search_btn" not in valid_ids_2
        assert "obs_step_2_bus_card_101" in valid_ids_2
        assert "obs_step_2_filter_sleeper" in valid_ids_2

    def test_epistemic_classification_separates_categories(self):
        assembler = ContextAssembler()
        task_state = _create_sample_task_state()

        obs = {
            "observation_id": "obs_999",
            "url": "https://travel.example.com",
            "title": "Bus Portal",
            "candidate_elements": [{"id": "btn_go", "role": "button"}],
        }
        memory_bundle = MemoryContextBundle(
            episodic_memories=[
                EpisodicMemoryRecord(
                    episode_id="ep_test",
                    task_type="bus_booking",
                    goal="Past bus trip to Chennai",
                    summary="Trip completed smoothly",
                    successful_strategy="Used morning bus",
                    outcome="SUCCESS",
                )
            ]
        )

        context = assembler.assemble(
            task_state=task_state,
            observation=obs,
            memory_bundle=memory_bundle,
            inferred_facts=["Inferred arrival time morning"],
        )

        epistemic = context.classify_epistemic_facts()
        assert "verified_facts" in epistemic
        assert "observed_facts" in epistemic
        assert "inferred_facts" in epistemic
        assert "historical_memory" in epistemic
        assert "proposed_actions" in epistemic

        # Verified facts must contain verified state
        verified_text = " ".join(epistemic["verified_facts"])
        assert "Task Status: RUNNING" in verified_text
        assert "SEARCH_FILLED" in verified_text

        # Observed facts must contain live observation ID
        observed_text = " ".join(epistemic["observed_facts"])
        assert "obs_999" in observed_text

        # Historical memory must contain past episodes
        historical_text = " ".join(epistemic["historical_memory"])
        assert "Trip completed smoothly" in historical_text or "Past bus trip to Chennai" in historical_text

    def test_privacy_safe_telemetry_logging_does_not_leak_raw_data(self):
        assembler = ContextAssembler()
        task_state = _create_sample_task_state()

        obs = {
            "observation_id": "obs_telemetry",
            "url": "https://travel.example.com",
            "candidate_elements": [{"id": "pwd_field", "role": "textbox"}],
        }

        context = assembler.assemble(task_state=task_state, observation=obs)
        telemetry = ContextAssembler.log_context_telemetry(context)

        # Telemetry reports category sizes and tokens
        assert "category_sizes_chars" in telemetry
        assert "estimated_tokens" in telemetry
        assert telemetry["element_count"] == 1
        assert telemetry["observation_id"] == "obs_telemetry"

        # Guarantee: Sensitive variable string does NOT appear as a key or plain field in telemetry
        telemetry_json = json.dumps(telemetry)
        assert "super_secret_password_123" not in telemetry_json


class TestPromptBuilder:
    """Tests for PromptBuilder prompt structure, core question, and JSON validation."""

    def test_prompt_asks_core_question_and_forbids_full_task_resolution(self):
        assembler = ContextAssembler()
        task_state = _create_sample_task_state()
        obs = {
            "observation_id": "obs_404",
            "candidate_elements": [{"id": "btn_click", "role": "button", "name": "Proceed"}],
        }
        context = assembler.assemble(task_state=task_state, observation=obs)

        prompt = PromptBuilder.build_prompt(context)

        # Invariant 1: Prompt asks the exact required question
        assert "Given the current verified state, what is the next valid action?" in prompt

        # Invariant 2: Explicit instruction not to solve the whole task
        assert "Do NOT solve the entire task again" in prompt
        assert "Decide ONLY the single next valid action" in prompt

        # Invariant 3: Epistemic sections explicitly labeled
        assert "### 1. VERIFIED FACTS (AUTHORITATIVE)" in prompt
        assert "### 2. CURRENT OBSERVED FACTS (LIVE OBSERVATION: obs_404)" in prompt
        assert "### 3. INFERRED FACTS & HYPOTHESES" in prompt
        assert "### 4. HISTORICAL MEMORY (REFERENCE ONLY)" in prompt
        assert "### 5. CONSTRAINTS & SAFETY RULES" in prompt
        assert "### 6. AVAILABLE ACTIONS & TOOLS" in prompt

    def test_prompt_warns_against_treating_historical_memory_as_current_state(self):
        assembler = ContextAssembler()
        task_state = _create_sample_task_state()
        memory_bundle = MemoryContextBundle(
            episodic_memories=[
                EpisodicMemoryRecord(
                    episode_id="ep_hist_1",
                    task_type="bus_booking",
                    goal="Past trip",
                    summary="Booked with discount",
                    successful_strategy="Used promo",
                    outcome="SUCCESS",
                    lessons_learned="Use coupon SAVE20",
                )
            ]
        )
        context = assembler.assemble(task_state=task_state, memory_bundle=memory_bundle)
        prompt = PromptBuilder.build_prompt(context)

        assert "NEVER treat historical memory as current browser or desktop state" in prompt
        assert "NEVER reuse selectors or element IDs from historical memory" in prompt

    def test_json_output_validation_accepts_valid_action(self):
        assembler = ContextAssembler()
        task_state = _create_sample_task_state()
        obs = {
            "observation_id": "obs_500",
            "candidate_elements": [{"id": "btn_confirm", "role": "button", "name": "Confirm Seat"}],
        }
        context = assembler.assemble(task_state=task_state, observation=obs)

        valid_raw = """```json
        {
          "thought": "The seat selection is verified; proceeding to click confirm seat.",
          "action": "click",
          "parameters": {
            "target_id": "obs_500_btn_confirm"
          },
          "expected_outcome": "Navigates to passenger details page"
        }
        ```"""

        result = PromptBuilder.parse_and_validate_decision(valid_raw, context=context)
        assert result.is_valid is True
        assert result.action == "click"
        assert result.parameters["target_id"] == "obs_500_btn_confirm"
        assert result.rejection_reason is None

    def test_json_output_validation_rejects_malformed_json(self):
        assembler = ContextAssembler()
        task_state = _create_sample_task_state()
        context = assembler.assemble(task_state=task_state)

        malformed_raw = "I will click on the button now because it is selected."
        result = PromptBuilder.parse_and_validate_decision(malformed_raw, context=context)

        assert result.is_valid is False
        assert "MALFORMED_JSON" in result.rejection_reason

    def test_json_output_validation_rejects_missing_required_fields(self):
        assembler = ContextAssembler()
        task_state = _create_sample_task_state()
        context = assembler.assemble(task_state=task_state)

        # Missing 'action'
        missing_action = json.dumps({"thought": "Thinking...", "parameters": {}})
        res1 = PromptBuilder.parse_and_validate_decision(missing_action, context=context)
        assert res1.is_valid is False
        assert "MISSING_REQUIRED_FIELD: Missing field 'action'" in res1.rejection_reason

        # Missing 'parameters'
        missing_params = json.dumps({"thought": "Thinking...", "action": "click"})
        res2 = PromptBuilder.parse_and_validate_decision(missing_params, context=context)
        assert res2.is_valid is False
        assert "MISSING_REQUIRED_FIELD: Missing field 'parameters'" in res2.rejection_reason

    def test_json_output_validation_rejects_stale_element_id_from_previous_observation(self):
        """
        Guarantees:
        The previous action must not automatically remain valid after page/state changes.
        Targeting an element from obs_100 when current is obs_101 is strictly rejected.
        """
        assembler = ContextAssembler()
        task_state = _create_sample_task_state()

        # Step 2 Observation is obs_101
        obs2 = {
            "observation_id": "obs_101",
            "candidate_elements": [
                {"id": "btn_next", "role": "button", "name": "Next Page"},
            ],
        }
        context = assembler.assemble(task_state=task_state, observation=obs2, decision_cycle=2)

        # Model tries to act on old element from step 1 (obs_100_btn_submit)
        stale_decision = json.dumps({
            "thought": "Submitting search again",
            "action": "click",
            "parameters": {
                "target_id": "obs_100_btn_submit"
            },
            "expected_outcome": "Results load"
        })

        result = PromptBuilder.parse_and_validate_decision(stale_decision, context=context)
        assert result.is_valid is False
        assert "STALE_OR_UNOBSERVED_ELEMENT_ID" in result.rejection_reason
        assert "obs_100_btn_submit" in result.rejection_reason
        assert "current observation 'obs_101'" in result.rejection_reason

    def test_json_output_validation_rejects_unknown_tool_action(self):
        assembler = ContextAssembler()
        task_state = _create_sample_task_state()
        context = assembler.assemble(task_state=task_state)

        invalid_action_raw = json.dumps({
            "thought": "Trying an unauthorized action",
            "action": "execute_bash_command",
            "parameters": {"cmd": "rm -rf /"},
        })

        result = PromptBuilder.parse_and_validate_decision(invalid_action_raw, context=context)
        assert result.is_valid is False
        assert "UNKNOWN_ACTION" in result.rejection_reason
