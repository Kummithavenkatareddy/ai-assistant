"""
Tests for SAM Layered Memory Architecture (Phase 3).
tests/architecture/test_layered_memory_architecture.py

Proves:
1. All 5 explicit memory layers have clear operational specifications and schemas.
2. Task Working Memory is authoritative for executing tasks and contains all required execution attributes.
3. Conversation memory is strictly non-authoritative and not a substitute for task state.
4. Episodic memory captures reusable experience but never overrides current observed state.
5. Selective memory retrieval strictly excludes unrelated preferences, semantic facts, and episodes.
6. Context budget limits are strictly enforced (never dumps entire database into prompts).
7. SQLite/task state remains the sole authoritative store without vector database dependency.
"""

import os
import time
import pytest
from contracts.task_state import CanonicalTaskState, TaskStateEnum
from persistence.task_state_store import TaskStateStore
from memory.memory_layers import (
    MemoryLayerType,
    MemoryLayerSpec,
    ALL_MEMORY_LAYER_SPECS,
    TaskWorkingMemory,
    ConversationSessionMemory,
    EpisodicMemoryRecord,
    SemanticMemoryRecord,
    UserPreferenceMemoryRecord,
    TASK_WORKING_SPEC,
    CONVERSATION_SESSION_SPEC,
    EPISODIC_SPEC,
    SEMANTIC_SPEC,
    USER_PREFERENCE_SPEC,
)
from memory.layered_memory_manager import (
    LayeredMemoryManager,
    MemoryContextBundle,
)


@pytest.fixture
def isolated_memory_manager(tmp_path):
    """Provides a fresh, isolated LayeredMemoryManager backed by a temporary SQLite database."""
    db_file = str(tmp_path / "test_memory_layers.db")
    task_store = TaskStateStore(db_path=db_file)
    manager = LayeredMemoryManager(db_path=db_file, task_store=task_store)
    return manager, task_store


# ==============================================================================
# Test 1: Layer Specifications and Ownership Verification
# ==============================================================================
def test_all_memory_layer_specifications(isolated_memory_manager):
    manager, _ = isolated_memory_manager

    assert len(ALL_MEMORY_LAYER_SPECS) == 5

    # Check Task Working Memory spec
    task_spec = manager.get_layer_spec(MemoryLayerType.TASK_WORKING)
    assert task_spec.is_authoritative is True
    assert task_spec.can_inject_into_prompt is True
    assert task_spec.max_prompt_size_chars == 2500
    assert "canonical_tasks" in task_spec.storage.lower()

    # Check Conversation Session Memory spec
    conv_spec = manager.get_layer_spec(MemoryLayerType.CONVERSATION_SESSION)
    assert conv_spec.is_authoritative is False  # Never authoritative for task state
    assert conv_spec.can_inject_into_prompt is True
    assert conv_spec.max_prompt_size_chars == 1000

    # Check Episodic Memory spec
    ep_spec = manager.get_layer_spec(MemoryLayerType.EPISODIC)
    assert ep_spec.is_authoritative is False  # Never overrides current observed state
    assert ep_spec.can_inject_into_prompt is True
    assert ep_spec.max_prompt_size_chars == 800

    # Check Semantic Memory spec
    sem_spec = manager.get_layer_spec(MemoryLayerType.SEMANTIC)
    assert sem_spec.is_authoritative is False
    assert sem_spec.max_prompt_size_chars == 800

    # Check User Preference Memory spec
    pref_spec = manager.get_layer_spec(MemoryLayerType.USER_PREFERENCE)
    assert pref_spec.is_authoritative is False
    assert pref_spec.max_prompt_size_chars == 500


# ==============================================================================
# Test 2: Task Working Memory contains all required attributes & is authoritative
# ==============================================================================
def test_task_working_memory_attributes_and_authority(isolated_memory_manager):
    manager, task_store = isolated_memory_manager

    canonical = CanonicalTaskState(
        task_id="task_exec_001",
        goal="Search buses from Nellore to Bangalore",
        status=TaskStateEnum.RUNNING.value,
        variables={"origin": "Nellore", "destination": "Bangalore", "seats": 2},
        current_milestone="select_seats",
        pending_user_input="Window seat",
        checkpoints=[{"milestone": "opened_portal", "summary": "Navigated to booking site"}],
        verified_artifacts=[{"artifact_id": "art_1", "artifact_type": "screenshot"}],
        recovery_state={"retry_count": 0, "last_recovery": None},
    )
    task_store.save_canonical_task(canonical)

    twm = manager.get_task_working_memory("task_exec_001")
    assert twm is not None
    assert twm.task_id == "task_exec_001"
    assert twm.goal == "Search buses from Nellore to Bangalore"
    assert twm.current_state == TaskStateEnum.RUNNING.value
    assert twm.variables == {"origin": "Nellore", "destination": "Bangalore", "seats": 2}
    assert twm.pending_input == "Window seat"
    assert len(twm.checkpoints) == 1
    assert len(twm.verified_actions) == 1
    assert len(twm.recovery_attempts) == 1

    # Formatted prompt contains authoritative variables & milestones
    prompt_str = twm.format_for_prompt()
    assert "Nellore" in prompt_str
    assert "Bangalore" in prompt_str
    assert "opened_portal" in prompt_str


# ==============================================================================
# Test 3: Conversation memory is not a substitute for task state
# ==============================================================================
def test_conversation_memory_strictly_separated_from_task_state(isolated_memory_manager):
    manager, task_store = isolated_memory_manager

    # 1. Create authoritative task
    canonical = CanonicalTaskState(
        task_id="task_auth_002",
        goal="Compile TypeScript project",
        status=TaskStateEnum.RUNNING.value,
        variables={"target": "dist/bundle.js"},
    )
    task_store.save_canonical_task(canonical)

    # 2. Record conversation turns in session memory
    manager.record_conversation_turn(
        session_id="session_dev_01",
        conversation_id="conv_dev_01",
        role="user",
        content="Hey Sam, can you make a joke about JavaScript?",
    )
    manager.record_conversation_turn(
        session_id="session_dev_01",
        conversation_id="conv_dev_01",
        role="assistant",
        content="Why do Java developers wear glasses? Because they don't C#!",
    )

    # 3. Retrieve conversation session
    conv_sess = manager.get_conversation_session("session_dev_01")
    assert conv_sess is not None
    assert len(conv_sess.turns) == 2

    # 4. Assert task working memory is untouched by conversational chit-chat
    twm = manager.get_task_working_memory("task_auth_002")
    assert twm.goal == "Compile TypeScript project"
    assert "joke" not in twm.to_dict()  # Conversation dialogue is not in task state


# ==============================================================================
# Test 4: Episodic memory never overrides current observed state
# ==============================================================================
def test_episodic_memory_never_overrides_observed_state(isolated_memory_manager):
    manager, task_store = isolated_memory_manager

    # Current executing task is waiting for user on origin
    active_task = CanonicalTaskState(
        task_id="task_bus_curr_003",
        goal="Book bus to Bangalore",
        status=TaskStateEnum.WAITING_FOR_USER.value,
        variables={"destination": "Bangalore", "origin": None},
        pending_question="Which city are you departing from?",
    )
    task_store.save_canonical_task(active_task)

    # Historical episodic memory had a previous successful trip from Hyderabad
    past_episode = EpisodicMemoryRecord(
        episode_id="ep_past_001",
        task_type="bus_search",
        goal="Book bus to Bangalore",
        summary="Booked bus from Hyderabad to Bangalore",
        successful_strategy="Used KSRTC portal with Hyderabad origin",
        tool_sequence=["browser_open", "fill_form", "checkout"],
        outcome="SUCCESS",
        lessons_learned="KSRTC booking requires seat selection before payment",
    )
    manager.store_episodic_memory(past_episode)

    # Retrieve memory bundle for active task
    bundle = manager.retrieve_relevant_memory(
        current_task=active_task,
        current_goal="Book bus to Bangalore",
        current_intent="bus_search",
    )

    # In bundle:
    # 1. Task Working Memory reflects WAITING_FOR_USER with origin=None
    assert bundle.task_working_memory.current_state == TaskStateEnum.WAITING_FOR_USER.value
    assert bundle.task_working_memory.variables.get("origin") is None

    # 2. Episodic memory is provided strictly as reference
    assert len(bundle.episodic_memories) == 1
    assert "Reference Only - Do Not Override Current State" in bundle.to_prompt_context()
    assert bundle.task_working_memory.current_state == TaskStateEnum.WAITING_FOR_USER.value


# ==============================================================================
# Test 5: Selective memory retrieval strictly excludes unrelated preferences
# ==============================================================================
def test_selective_retrieval_excludes_unrelated_preferences(isolated_memory_manager):
    manager, task_store = isolated_memory_manager

    # 1. Store preferences across different categories
    # Preference A: Spotify
    manager.store_user_preference(UserPreferenceMemoryRecord(
        preference_id="pref_spot_1",
        key="spotify_favorite_playlist",
        category="spotify",
        value="Rock Classics",
        applicable_tools=["spotify_play", "spotify_search"],
        applicable_intents=["music_play"],
    ))

    # Preference B: IDE
    manager.store_user_preference(UserPreferenceMemoryRecord(
        preference_id="pref_ide_1",
        key="vscode_color_theme",
        category="code",
        value="Dark High Contrast",
        applicable_tools=["vscode", "terminal"],
        applicable_intents=["code_edit"],
    ))

    # Preference C: Travel (relevant)
    manager.store_user_preference(UserPreferenceMemoryRecord(
        preference_id="pref_bus_1",
        key="bus_seat_preference",
        category="travel",
        value="Window Sleeper",
        applicable_tools=["bus_search", "browser_booking"],
        applicable_intents=["bus_search", "travel_booking"],
    ))

    # 2. Retrieve memories for active bus booking task
    active_task = CanonicalTaskState(
        task_id="task_bus_005",
        goal="Book bus ticket from Nellore to Bangalore",
        intent="bus_search",
        active_tool="bus_search",
    )
    task_store.save_canonical_task(active_task)

    bundle = manager.retrieve_relevant_memory(
        current_task=active_task,
        current_app_or_tool="bus_search",
        current_intent="bus_search",
    )

    prompt = bundle.to_prompt_context()

    # ASSERTIONS:
    # Relevant travel preference IS included
    assert "bus_seat_preference" in prompt
    assert "Window Sleeper" in prompt

    # Unrelated preferences are STRICTLY EXCLUDED
    assert "Rock Classics" not in prompt
    assert "spotify_favorite_playlist" not in prompt
    assert "Dark High Contrast" not in prompt
    assert "vscode_color_theme" not in prompt


# ==============================================================================
# Test 6: Selective memory retrieval excludes unrelated semantic and episodic memories
# ==============================================================================
def test_selective_retrieval_excludes_unrelated_semantic_and_episodic(isolated_memory_manager):
    manager, task_store = isolated_memory_manager

    # 1. Semantic Knowledge
    # Relevant fact:
    manager.store_semantic_memory(SemanticMemoryRecord(
        record_id="sem_1",
        concept="RTC Complex",
        category="travel",
        content="Nellore main bus terminal is RTC Complex near Trunk Road",
        related_entities=["Nellore", "RTC Complex", "bus"],
    ))
    # Unrelated facts:
    manager.store_semantic_memory(SemanticMemoryRecord(
        record_id="sem_2",
        concept="Eiffel Tower",
        category="geography",
        content="The Eiffel Tower is a wrought-iron lattice tower located in Paris, France",
        related_entities=["Paris", "France"],
    ))
    manager.store_semantic_memory(SemanticMemoryRecord(
        record_id="sem_3",
        concept="Git Rebase",
        category="programming",
        content="git rebase reapplies commits on top of another base tip",
        related_entities=["Git", "version control"],
    ))

    # 2. Episodic Memories
    # Relevant episode:
    manager.store_episodic_memory(EpisodicMemoryRecord(
        episode_id="ep_bus_1",
        task_type="bus_search",
        goal="Book bus Nellore to Bangalore",
        summary="Navigated to bus portal and selected Morning Express",
        successful_strategy="Direct portal search",
        outcome="SUCCESS",
    ))
    # Unrelated episode:
    manager.store_episodic_memory(EpisodicMemoryRecord(
        episode_id="ep_git_1",
        task_type="git_fix",
        goal="Resolve merge conflict in auth.py",
        summary="Resolved three-way conflict in git",
        successful_strategy="Git checkout ours",
        outcome="SUCCESS",
    ))

    # 3. Retrieve for bus task
    active_task = CanonicalTaskState(
        task_id="task_bus_006",
        goal="Search buses from Nellore RTC Complex to Bangalore",
        intent="bus_search",
    )
    task_store.save_canonical_task(active_task)

    bundle = manager.retrieve_relevant_memory(
        current_task=active_task,
        current_goal="Search buses from Nellore RTC Complex to Bangalore",
        current_intent="bus_search",
    )

    prompt = bundle.to_prompt_context()

    # ASSERTIONS:
    # Relevant memories are INCLUDED
    assert "RTC Complex" in prompt
    assert "Morning Express" in prompt

    # Unrelated memories are STRICTLY EXCLUDED
    assert "Eiffel Tower" not in prompt
    assert "Paris" not in prompt
    assert "Git Rebase" not in prompt
    assert "auth.py" not in prompt
    assert "merge conflict" not in prompt


# ==============================================================================
# Test 7: Budget capping prevents dumping entire database into prompt
# ==============================================================================
def test_prompt_budget_capping_never_dumps_entire_database(isolated_memory_manager):
    manager, task_store = isolated_memory_manager

    # Add dozens of records
    for i in range(25):
        manager.store_semantic_memory(SemanticMemoryRecord(
            record_id=f"sem_bulk_{i}",
            concept=f"Travel tip {i}",
            category="travel",
            content=f"Detailed intercity bus travel advice item number {i} with long description text" * 3,
            related_entities=["travel", "bus"],
        ))

    active_task = CanonicalTaskState(
        task_id="task_budget_007",
        goal="Bus travel tips for intercity trip",
        intent="bus_search",
    )
    task_store.save_canonical_task(active_task)

    # Set strict character cap
    max_cap = 1200
    bundle = manager.retrieve_relevant_memory(
        current_task=active_task,
        current_goal="Bus travel tips for intercity trip",
        max_total_chars=max_cap,
    )

    prompt = bundle.to_prompt_context()

    # Total prompt string MUST NEVER exceed max_cap
    assert len(prompt) <= max_cap
    # Only a bounded subset of tips included, not all 25
    assert len(bundle.semantic_memories) <= 3


# ==============================================================================
# Test 8: SQLite is authoritative without vector store as task store
# ==============================================================================
def test_sqlite_authoritative_for_task_store(isolated_memory_manager):
    manager, task_store = isolated_memory_manager

    task = CanonicalTaskState(
        task_id="task_sqlite_auth_008",
        goal="Direct SQLite verification",
        status=TaskStateEnum.RUNNING.value,
        variables={"step": 1},
    )
    task_store.save_canonical_task(task)

    # Update state via atomic task store transition
    task_store.transition_task_state(
        task_id="task_sqlite_auth_008",
        to_state=TaskStateEnum.WAITING_FOR_USER.value,
        from_state=TaskStateEnum.RUNNING.value,
        updates={"variables": {"step": 2, "clarification": "needed"}},
    )

    # Layered memory manager directly reflects SQLite state
    twm = manager.get_task_working_memory("task_sqlite_auth_008")
    assert twm.current_state == TaskStateEnum.WAITING_FOR_USER.value
    assert twm.variables.get("step") == 2
