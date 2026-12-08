"""
Phase 2A.5 Validation Suite: Context Engineering / Context Management Foundation.
tests/core/test_phase2a5_context_engineering.py

Tests:
1. ContextPackage can be constructed
2. ContextPackage is serializable (to_dict)
3. Empty optional sections are valid
4. Context metadata contains session_id, turn_id, interaction_type
5. Context version exists ("1")
6. CHAT context includes instructions, user input, short-term context, output format
7. CHAT does not automatically include unrelated task tools
8. CHAT does not include unrelated task execution state
9. TASK context can include user input, short-term context, active task context, relevant tools, output format
10. Active task ID propagates correctly
11. CLARIFICATION context includes pending interaction
12. TASK_CONTROL does not unnecessarily invoke expensive context assembly
13. Empty memory provider is valid
14. Empty retrieval provider is valid
15. Future providers can supply structured items without coupling ContextPackage
16. Boundary: Context Manager does not create a new SessionContext
17. Boundary: Context Manager does not invoke TaskScheduler
18. Boundary: Context Manager does not invoke AgentHarness
19. Boundary: Context Manager does not invoke browser/WhatsApp automation
20. Boundary: Context Manager does not call an external LLM
21. Identity: Session ID propagation
22. Identity: Turn ID propagation
23. Identity: Interaction type propagation
24. Budgeting: Recent history is bounded
25. Budgeting: Retrieved items are bounded
26. Budgeting: Memory items are bounded
27. Budgeting: Tool definitions are bounded
28. Observability: Context assembly emits CONTEXT_ASSEMBLED event
"""

import json
from typing import Optional, Dict, Any
import pytest
from unittest.mock import MagicMock, patch

from interaction.sessions.context import SessionContext, TurnContext
from interaction.sessions.manager import get_session_manager, reset_session_manager
from contracts.decision_routing import InteractionType, InteractionDecision
from interaction.context.types import (
    ContextPackage,
    UserInputComponent,
    FactItem,
    ToolDefinition,
    MemoryItem,
    ShortTermContextComponent,
    OutputFormatComponent,
    MemoryProvider,
    RetrievalProvider,
)
from interaction.context.policies import ContextPolicy, PolicyConfig
from interaction.context.manager import (
    ContextManager,
    get_context_manager,
    reset_context_manager,
)


def _make_decision(
    interaction_type: InteractionType,
    text: str,
    session_id: str = "sess_1",
    turn_id: str = "turn_1",
    confidence: float = 0.95,
    reason: str = "test",
    active_task_id: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
    normalized_text: Optional[str] = None,
) -> InteractionDecision:
    norm = normalized_text if normalized_text is not None else text.lower().rstrip("?!.").strip()
    return InteractionDecision(
        interaction_type=interaction_type,
        confidence=confidence,
        normalized_text=norm,
        original_text=text,
        reason=reason,
        session_id=session_id,
        turn_id=turn_id,
        active_task_id=active_task_id,
        metadata=metadata or {},
    )


@pytest.fixture(autouse=True)
def clean_singletons():
    """Ensure clean singletons between tests."""
    reset_session_manager()
    reset_context_manager()
    yield
    reset_session_manager()
    reset_context_manager()


class TestPhase2A5ContextEngineering:

    # -----------------------------------------------------------------------
    # 1. Contract Tests
    # -----------------------------------------------------------------------

    def test_01_context_package_can_be_constructed(self):
        """1. ContextPackage can be constructed with canonical fields."""
        pkg = ContextPackage(
            session_id="sess_123",
            turn_id="turn_456",
            interaction_type=InteractionType.CHAT,
            context_version="1",
            instructions="Be helpful.",
            user_input=UserInputComponent(
                original_text="Hello",
                normalized_text="hello",
                turn_id="turn_456",
            ),
        )
        assert pkg.session_id == "sess_123"
        assert pkg.turn_id == "turn_456"
        assert pkg.interaction_type == InteractionType.CHAT
        assert pkg.context_version == "1"
        assert pkg.instructions == "Be helpful."
        assert pkg.user_input is not None
        assert pkg.user_input.original_text == "Hello"

    def test_02_context_package_is_serializable(self):
        """2. ContextPackage is serializable to dict and valid JSON."""
        pkg = ContextPackage(
            session_id="sess_100",
            turn_id="turn_200",
            interaction_type=InteractionType.TASK,
            context_version="1",
            active_task_id="task_999",
            instructions="Do task.",
            user_input=UserInputComponent("Open Chrome", "open chrome", "turn_200"),
            retrieved_facts=[FactItem("f1", "Chrome is a browser", "search", 0.9)],
            tools=[ToolDefinition("open_browser", "Opens browser", {"url": "str"}, "browser")],
            short_term_context=ShortTermContextComponent(
                recent_turns=[{"role": "user", "text": "hi"}],
                active_task_summary="Active task: task_999",
            ),
            long_term_memory=[MemoryItem("m1", "user_browser", "Chrome", "preference")],
            output_format=OutputFormatComponent("action_plan", "Plan steps"),
            metadata={"source": "test"},
        )
        data = pkg.to_dict()
        assert isinstance(data, dict)
        assert data["session_id"] == "sess_100"
        assert data["interaction_type"] == "TASK"
        assert data["active_task_id"] == "task_999"
        assert len(data["retrieved_facts"]) == 1
        assert len(data["tools"]) == 1
        assert len(data["long_term_memory"]) == 1
        assert data["output_format"]["format_type"] == "action_plan"

        # Verify JSON serializability
        serialized = json.dumps(data)
        assert "open_browser" in serialized
        deserialized = json.loads(serialized)
        assert deserialized["session_id"] == "sess_100"

    def test_03_empty_optional_sections_valid(self):
        """3. Empty optional sections are valid."""
        pkg = ContextPackage(
            session_id="sess_min",
            turn_id="turn_min",
            interaction_type=InteractionType.CHAT,
        )
        assert pkg.instructions is None
        assert pkg.user_input is None
        assert pkg.retrieved_facts == []
        assert pkg.tools == []
        assert pkg.short_term_context is None
        assert pkg.long_term_memory == []
        assert pkg.output_format is None

        data = pkg.to_dict()
        assert data["session_id"] == "sess_min"
        assert data["instructions"] is None
        assert data["tools"] == []

    def test_04_context_metadata_contains_required_fields(self):
        """4. Context metadata/identity contains session_id, turn_id, interaction_type."""
        pkg = ContextPackage(
            session_id="sess_abc",
            turn_id="turn_def",
            interaction_type=InteractionType.CLARIFICATION,
        )
        assert pkg.session_id == "sess_abc"
        assert pkg.turn_id == "turn_def"
        assert pkg.interaction_type == InteractionType.CLARIFICATION

    def test_05_context_version_exists(self):
        """5. Context version exists and defaults to '1'."""
        pkg = ContextPackage(
            session_id="sess_1",
            turn_id="turn_1",
            interaction_type=InteractionType.CHAT,
        )
        assert pkg.context_version == "1"

    # -----------------------------------------------------------------------
    # 2. CHAT Context Tests
    # -----------------------------------------------------------------------

    def test_06_chat_context_includes_core_components(self):
        """6. CHAT context includes instructions, user input, short-term context, output format."""
        session = SessionContext(session_id="sess_chat")
        turn = session.create_turn("What is asyncio?", interaction_type=InteractionType.CHAT)
        decision = _make_decision(
            interaction_type=InteractionType.CHAT,
            text="What is asyncio?",
            session_id=session.session_id,
            turn_id=turn.turn_id,
        )

        cm = get_context_manager()
        pkg = cm.build(
            session_context=session,
            turn_context=turn,
            interaction_decision=decision,
        )

        assert pkg.instructions is not None
        assert "Buddy" in pkg.instructions
        assert pkg.user_input is not None
        assert pkg.user_input.normalized_text == "what is asyncio"
        assert pkg.short_term_context is not None
        assert pkg.output_format is not None
        assert pkg.output_format.format_type == "conversational_text"

    def test_07_chat_does_not_include_unrelated_task_tools(self):
        """7. CHAT does not automatically include unrelated task tools."""
        session = SessionContext(session_id="sess_chat")
        turn = session.create_turn("Tell me a joke", interaction_type=InteractionType.CHAT)
        decision = _make_decision(
            interaction_type=InteractionType.CHAT,
            text="Tell me a joke",
            session_id=session.session_id,
            turn_id=turn.turn_id,
        )

        browser_tool = ToolDefinition("browser_click", "Clicks browser", {}, category="browser")
        whatsapp_tool = ToolDefinition("send_whatsapp", "Sends whatsapp", {}, category="whatsapp")

        cm = get_context_manager()
        pkg = cm.build(
            session_context=session,
            turn_context=turn,
            interaction_decision=decision,
            available_tools=[browser_tool, whatsapp_tool],
        )

        # In CHAT, policy specifies include_tools=False
        assert pkg.tools == []

    def test_08_chat_does_not_include_unrelated_task_execution_state(self):
        """8. CHAT does not include unrelated task execution state/tool results."""
        session = SessionContext(session_id="sess_chat")
        session.recent_tool_results = [{"tool": "browser_open", "result": "ok"}]
        turn = session.create_turn("What is Python?", interaction_type=InteractionType.CHAT)
        decision = _make_decision(
            interaction_type=InteractionType.CHAT,
            text="What is Python?",
            session_id=session.session_id,
            turn_id=turn.turn_id,
        )

        cm = get_context_manager()
        pkg = cm.build(
            session_context=session,
            turn_context=turn,
            interaction_decision=decision,
        )

        assert pkg.short_term_context is not None
        assert pkg.short_term_context.recent_tool_results == []

    # -----------------------------------------------------------------------
    # 3. TASK Context Tests
    # -----------------------------------------------------------------------

    def test_09_task_context_includes_task_components(self):
        """9. TASK context can include user input, short-term context, active task context, relevant tools, output format."""
        session = SessionContext(session_id="sess_task")
        session.active_task_id = "task_404"
        session.recent_tool_results = [{"tool": "chrome_navigate", "result": "success"}]
        turn = session.create_turn("Open Chrome and navigate to Google", interaction_type=InteractionType.TASK)
        decision = _make_decision(
            interaction_type=InteractionType.TASK,
            text="Open Chrome and navigate to Google",
            session_id=session.session_id,
            turn_id=turn.turn_id,
            active_task_id="task_404",
        )

        tools = [
            ToolDefinition("open_browser", "Open browser", {}, category="browser"),
            ToolDefinition("search_web", "Search web", {}, category="browser"),
        ]

        cm = get_context_manager()
        pkg = cm.build(
            session_context=session,
            turn_context=turn,
            interaction_decision=decision,
            available_tools=tools,
        )

        assert pkg.interaction_type == InteractionType.TASK
        assert pkg.user_input is not None
        assert pkg.short_term_context is not None
        assert pkg.short_term_context.active_task_summary == "Active task: task_404"
        assert len(pkg.short_term_context.recent_tool_results) == 1
        assert len(pkg.tools) == 2
        assert pkg.output_format is not None
        assert pkg.output_format.format_type == "action_plan"

    def test_10_active_task_id_propagates_correctly(self):
        """10. Active task ID propagates correctly from session and decision."""
        session = SessionContext(session_id="sess_task")
        session.active_task_id = "task_sync_99"
        turn = session.create_turn("Continue the task", interaction_type=InteractionType.TASK)
        decision = _make_decision(
            interaction_type=InteractionType.TASK,
            text="Continue the task",
            session_id=session.session_id,
            turn_id=turn.turn_id,
            active_task_id="task_sync_99",
        )

        cm = get_context_manager()
        pkg = cm.build(
            session_context=session,
            turn_context=turn,
            interaction_decision=decision,
        )

        assert pkg.active_task_id == "task_sync_99"

    # -----------------------------------------------------------------------
    # 4. CLARIFICATION Context Tests
    # -----------------------------------------------------------------------

    def test_11_clarification_includes_pending_interaction(self):
        """11. Pending interaction context is included when applicable."""
        session = SessionContext(session_id="sess_clarify")
        session.pending_interaction = {
            "type": "disambiguate_contact",
            "query": "Suhas",
            "options": ["Suhas College", "Suhas Office"],
        }
        turn = session.create_turn("The one from college.", interaction_type=InteractionType.CLARIFICATION)
        decision = _make_decision(
            interaction_type=InteractionType.CLARIFICATION,
            text="The one from college.",
            session_id=session.session_id,
            turn_id=turn.turn_id,
        )

        cm = get_context_manager()
        pkg = cm.build(
            session_context=session,
            turn_context=turn,
            interaction_decision=decision,
        )

        assert pkg.interaction_type == InteractionType.CLARIFICATION
        assert pkg.short_term_context is not None
        assert pkg.short_term_context.pending_interaction is not None
        assert pkg.short_term_context.pending_interaction["type"] == "disambiguate_contact"
        assert pkg.output_format.format_type == "disambiguation_answer"

    # -----------------------------------------------------------------------
    # 5. CONTROL Fast-Path Tests
    # -----------------------------------------------------------------------

    def test_12_task_control_bypasses_expensive_assembly(self):
        """12. TASK_CONTROL does not unnecessarily invoke expensive context assembly/retrieval."""
        session = SessionContext(session_id="sess_ctrl")
        session.active_task_id = "task_running"
        turn = session.create_turn("Cancel that.", interaction_type=InteractionType.TASK_CONTROL)
        decision = _make_decision(
            interaction_type=InteractionType.TASK_CONTROL,
            text="Cancel that.",
            session_id=session.session_id,
            turn_id=turn.turn_id,
            active_task_id="task_running",
        )

        mock_retrieval = MagicMock()
        mock_memory = MagicMock()

        cm = get_context_manager()
        pkg = cm.build(
            session_context=session,
            turn_context=turn,
            interaction_decision=decision,
            retrieval_provider=mock_retrieval,
            memory_provider=mock_memory,
        )

        # Control fast-path
        assert pkg.interaction_type == InteractionType.TASK_CONTROL
        assert pkg.instructions is None
        assert pkg.short_term_context is None
        assert pkg.retrieved_facts == []
        assert pkg.tools == []
        assert pkg.long_term_memory == []
        assert pkg.output_format is None
        assert pkg.user_input is not None
        assert pkg.user_input.original_text == "Cancel that."

        # Providers must not be called
        mock_retrieval.get_relevant_facts.assert_not_called()
        mock_memory.get_relevant_memories.assert_not_called()

    # -----------------------------------------------------------------------
    # 6. Memory & Retrieval Extension Point Tests
    # -----------------------------------------------------------------------

    def test_13_empty_memory_provider_is_valid(self):
        """13. Empty memory provider is valid."""
        session = SessionContext(session_id="sess_test")
        turn = session.create_turn("Hello", interaction_type=InteractionType.CHAT)
        cm = get_context_manager()
        pkg = cm.build(session_context=session, turn_context=turn, memory_provider=None)
        assert pkg.long_term_memory == []

    def test_14_empty_retrieval_provider_is_valid(self):
        """14. Empty retrieval provider is valid."""
        session = SessionContext(session_id="sess_test")
        turn = session.create_turn("Open docs", interaction_type=InteractionType.TASK)
        cm = get_context_manager()
        pkg = cm.build(session_context=session, turn_context=turn, retrieval_provider=None)
        assert pkg.retrieved_facts == []

    def test_15_future_providers_supply_structured_items(self):
        """15. Future providers can supply structured items without coupling ContextPackage."""
        class DummyMemoryProvider:
            def get_relevant_memories(self, query: str, limit: int = 5):
                return [
                    MemoryItem("mem_1", "favorite_editor", "VS Code", "preference"),
                    MemoryItem("mem_2", "user_city", "Hyderabad", "profile"),
                ]

        class DummyRetrievalProvider:
            def get_relevant_facts(self, query: str, limit: int = 5):
                return [
                    FactItem("fact_1", "FastAPI is a Python web framework", "docs", 0.95),
                ]

        session = SessionContext(session_id="sess_test")
        turn = session.create_turn("Create a FastAPI server", interaction_type=InteractionType.TASK)
        decision = _make_decision(
            interaction_type=InteractionType.TASK,
            text="Create a FastAPI server",
            session_id=session.session_id,
            turn_id=turn.turn_id,
        )

        cm = get_context_manager()
        pkg = cm.build(
            session_context=session,
            turn_context=turn,
            interaction_decision=decision,
            memory_provider=DummyMemoryProvider(),
            retrieval_provider=DummyRetrievalProvider(),
        )

        assert len(pkg.long_term_memory) == 2
        assert pkg.long_term_memory[0].key == "favorite_editor"
        assert len(pkg.retrieved_facts) == 1
        assert "FastAPI" in pkg.retrieved_facts[0].content

    # -----------------------------------------------------------------------
    # 7. Boundary Tests
    # -----------------------------------------------------------------------

    def test_16_boundary_does_not_create_new_session_context(self):
        """16. Context Manager does not create a new SessionContext."""
        sm = get_session_manager()
        initial_sessions = len(sm._sessions)

        cm = get_context_manager()
        cm.build(
            turn_context=TurnContext(turn_id="turn_x", session_id="sess_x"),
            interaction_decision=_make_decision(
                interaction_type=InteractionType.CHAT,
                text="hi",
                session_id="sess_x",
                turn_id="turn_x",
            ),
        )

        # No new session created in SessionManager
        assert len(sm._sessions) == initial_sessions

    def test_17_boundary_does_not_invoke_deterministic_scheduler(self):
        """17. Context Manager does not invoke DeterministicScheduler."""
        with patch("orchestration.scheduling.scheduler.DeterministicScheduler") as mock_ts:
            cm = get_context_manager()
            cm.build(
                turn_context=TurnContext(turn_id="t1", session_id="s1"),
                interaction_decision=_make_decision(
                    interaction_type=InteractionType.TASK,
                    text="do work",
                    session_id="s1",
                    turn_id="t1",
                ),
            )
            mock_ts.assert_not_called()

    def test_18_boundary_does_not_invoke_agent_harness(self):
        """18. Context Manager does not invoke AgentHarness."""
        with patch("execution.harness.AgentHarness") as mock_ah:
            cm = get_context_manager()
            cm.build(
                turn_context=TurnContext(turn_id="t1", session_id="s1"),
                interaction_decision=_make_decision(
                    interaction_type=InteractionType.TASK,
                    text="run task",
                    session_id="s1",
                    turn_id="t1",
                ),
            )
            mock_ah.assert_not_called()

    def test_19_boundary_does_not_invoke_browser_or_whatsapp(self):
        """19. Context Manager does not invoke browser/WhatsApp automation."""
        with patch("execution.tools.calling_layer.ToolCallingLayer") as mock_tcl:
            cm = get_context_manager()
            cm.build(
                turn_context=TurnContext(turn_id="t1", session_id="s1"),
                interaction_decision=_make_decision(
                    interaction_type=InteractionType.TASK,
                    text="open browser",
                    session_id="s1",
                    turn_id="t1",
                ),
            )
            mock_tcl.assert_not_called()

    def test_20_boundary_does_not_call_external_llm(self):
        """20. Context Manager does not call an external LLM merely to build context."""
        with patch("providers.llm.gateway.generate_chat") as mock_gw:
            cm = get_context_manager()
            cm.build(
                turn_context=TurnContext(turn_id="t1", session_id="s1"),
                interaction_decision=_make_decision(
                    interaction_type=InteractionType.CHAT,
                    text="What is life?",
                    session_id="s1",
                    turn_id="t1",
                ),
            )
            mock_gw.assert_not_called()

    # -----------------------------------------------------------------------
    # 8. Identity Propagation Tests
    # -----------------------------------------------------------------------

    def test_21_identity_session_id_propagation(self):
        """21. Session ID propagation from session and decision."""
        session = SessionContext(session_id="sess_custom_id_777")
        turn = session.create_turn("Hello")
        decision = _make_decision(
            interaction_type=InteractionType.CHAT,
            text="Hello",
            session_id=session.session_id,
            turn_id=turn.turn_id,
        )

        cm = get_context_manager()
        pkg = cm.build(session_context=session, turn_context=turn, interaction_decision=decision)
        assert pkg.session_id == "sess_custom_id_777"

    def test_22_identity_turn_id_propagation(self):
        """22. Turn ID propagation to package and user_input component."""
        session = SessionContext(session_id="sess_1")
        turn = session.create_turn("Hello")
        decision = _make_decision(
            interaction_type=InteractionType.CHAT,
            text="Hello",
            session_id=session.session_id,
            turn_id=turn.turn_id,
        )

        cm = get_context_manager()
        pkg = cm.build(session_context=session, turn_context=turn, interaction_decision=decision)
        assert pkg.turn_id == turn.turn_id
        assert pkg.user_input is not None
        assert pkg.user_input.turn_id == turn.turn_id

    def test_23_identity_interaction_type_propagation(self):
        """23. Interaction type propagation."""
        for itype in [InteractionType.CHAT, InteractionType.TASK, InteractionType.CLARIFICATION]:
            decision = _make_decision(
                interaction_type=itype,
                text="test",
                session_id="s1",
                turn_id="t1",
            )
            cm = get_context_manager()
            pkg = cm.build(interaction_decision=decision)
            assert pkg.interaction_type == itype

    # -----------------------------------------------------------------------
    # 9. Budgeting Tests
    # -----------------------------------------------------------------------

    def test_24_budgeting_recent_history_bounded(self):
        """24. Recent history is bounded by policy (e.g. max 5 turns = 10 msgs)."""
        session = SessionContext(session_id="sess_long")
        # Add 30 turns of history
        for i in range(30):
            session.add_history_message("user", f"user message {i}")
            session.add_history_message("assistant", f"bot reply {i}")

        turn = session.create_turn("latest message", interaction_type=InteractionType.CHAT)
        decision = _make_decision(
            interaction_type=InteractionType.CHAT,
            text="latest message",
            session_id=session.session_id,
            turn_id=turn.turn_id,
        )

        cm = get_context_manager()
        pkg = cm.build(session_context=session, turn_context=turn, interaction_decision=decision)

        assert pkg.short_term_context is not None
        # Default policy max_recent_turns is 5 (so limit=10 messages)
        assert len(pkg.short_term_context.recent_turns) <= 10

    def test_25_budgeting_retrieved_items_bounded(self):
        """25. Retrieved items are bounded by policy (e.g. max 5)."""
        class HighVolumeRetrieval:
            def get_relevant_facts(self, query: str, limit: int = 5):
                return [FactItem(f"f_{i}", f"fact content {i}") for i in range(25)]

        session = SessionContext(session_id="sess_task")
        turn = session.create_turn("search query", interaction_type=InteractionType.TASK)
        decision = _make_decision(
            interaction_type=InteractionType.TASK,
            text="search query",
            session_id=session.session_id,
            turn_id=turn.turn_id,
        )

        cm = get_context_manager()
        pkg = cm.build(
            session_context=session,
            turn_context=turn,
            interaction_decision=decision,
            retrieval_provider=HighVolumeRetrieval(),
        )

        # Policy max_retrieved_facts is 5
        assert len(pkg.retrieved_facts) <= 5

    def test_26_budgeting_memory_items_bounded(self):
        """26. Memory items are bounded by policy (e.g. max 3)."""
        class HighVolumeMemory:
            def get_relevant_memories(self, query: str, limit: int = 5):
                return [MemoryItem(f"m_{i}", f"key_{i}", f"val_{i}") for i in range(20)]

        session = SessionContext(session_id="sess_chat")
        turn = session.create_turn("hello", interaction_type=InteractionType.CHAT)
        decision = _make_decision(
            interaction_type=InteractionType.CHAT,
            text="hello",
            session_id=session.session_id,
            turn_id=turn.turn_id,
        )

        cm = get_context_manager()
        pkg = cm.build(
            session_context=session,
            turn_context=turn,
            interaction_decision=decision,
            memory_provider=HighVolumeMemory(),
        )

        # Policy max_memory_items for CHAT is 3
        assert len(pkg.long_term_memory) <= 3

    def test_27_budgeting_tool_definitions_bounded(self):
        """27. Tool definitions are bounded by policy (e.g. max 10)."""
        tools = [ToolDefinition(f"tool_{i}", f"desc_{i}", category="task") for i in range(30)]

        session = SessionContext(session_id="sess_task")
        turn = session.create_turn("perform task", interaction_type=InteractionType.TASK)
        decision = _make_decision(
            interaction_type=InteractionType.TASK,
            text="perform task",
            session_id=session.session_id,
            turn_id=turn.turn_id,
        )

        cm = get_context_manager()
        pkg = cm.build(
            session_context=session,
            turn_context=turn,
            interaction_decision=decision,
            available_tools=tools,
        )

        # Policy max_tools is 10
        assert len(pkg.tools) <= 10

    # -----------------------------------------------------------------------
    # 10. Observability Tests
    # -----------------------------------------------------------------------

    def test_28_observability_emits_context_assembled_event(self):
        """28. Context assembly emits CONTEXT_ASSEMBLED event with safe metadata."""
        with patch("interaction.context.manager.emit_event") as mock_emit:
            session = SessionContext(session_id="sess_obs")
            turn = session.create_turn("What is asyncio?")
            decision = _make_decision(
                interaction_type=InteractionType.CHAT,
                text="What is asyncio?",
                session_id=session.session_id,
                turn_id=turn.turn_id,
            )

            cm = get_context_manager()
            pkg = cm.build(session_context=session, turn_context=turn, interaction_decision=decision)

            mock_emit.assert_called_once()
            event_name, payload = mock_emit.call_args[0]
            assert event_name == "CONTEXT_ASSEMBLED"
            assert payload["session_id"] == "sess_obs"
            assert payload["turn_id"] == turn.turn_id
            assert payload["interaction_type"] == "CHAT"
            assert payload["context_version"] == "1"
            assert payload["has_instructions"] is True
            assert payload["has_user_input"] is True
            assert payload["tools_count"] == 0
            assert "api_key" not in payload
