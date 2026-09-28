"""
End-to-End Behavior Scenario Tests for R3 Persistent Memory.

Covers all 10 required behavior scenarios:
1. "Remember that I prefer dark mode" -> persistent SQLite record + vector index created.
2. "What UI theme do I prefer?" -> semantic retrieval finds relevant preference even without exact wording.
3. "Open Spotify" -> task executes but is NOT automatically stored as permanent memory.
4. "Remember that my main project is Buddy" -> persistent memory retrieval returns Buddy.
5. "I prefer coffee" -> later "I prefer tea now" -> contradiction lifecycle sets coffee to SUPERSEDED, tea to ACTIVE.
6. "Remember my API key is sk-..." -> secret is rejected/sanitized and NEVER embedded/persisted.
7. Delete memory ("forget that I prefer dark mode") -> SQLite record deactivated, vector entry removed, retrieval empty.
8. Delete Chroma/vector index -> SQLite memories intact, rebuild_index() restores semantic retrieval.
9. Vector retrieval unavailable/corrupt -> safe fallback to structured retrieval without crashing or fabricating context.
10. Task context embeddings -> isolated in TaskContextIndex, never appears as long-term persistent memory.
"""

import pytest
from memory.models import MemoryItem, MemoryType, MemoryStatus
from memory.storage.sqlite_store import AuthoritativeMemoryStore
from memory.retrieval.vector_store import MemoryVectorStore
from memory.retrieval.hybrid_retriever import HybridMemoryRetriever
from memory.embeddings.embedding_provider import DefaultEmbeddingProvider
from memory.policy.memory_policy import MemoryPolicy
from memory.service.memory_service import MemoryService
from core.task_context_index import TaskContextIndex


@pytest.fixture
def memory_scenario_env(tmp_path):
    db_path = str(tmp_path / "scenarios.db")
    provider = DefaultEmbeddingProvider(dimension=384, version="1.0.0")
    store = AuthoritativeMemoryStore(db_path=db_path)
    vector_store = MemoryVectorStore(db_path=db_path, embedding_provider=provider)
    retriever = HybridMemoryRetriever(store=store, vector_store=vector_store)
    policy = MemoryPolicy(store=store)

    service = MemoryService(
        store=store,
        vector_store=vector_store,
        embedding_provider=provider,
        retriever=retriever,
        policy=policy,
    )
    return service, store, vector_store, provider


# Scenario 1 & 2: Explicit preference remembering + Semantic retrieval without exact wording
def test_scenario_1_and_2_theme_preference_and_semantic_recall(memory_scenario_env):
    service, store, vector_store, _ = memory_scenario_env

    # User: "Remember that I prefer dark mode."
    saved = service.remember("Remember that I prefer dark mode.")
    assert saved is not None
    assert saved.key == "ui.theme"
    assert saved.value == "dark"
    assert saved.status == MemoryStatus.ACTIVE
    assert vector_store.count() == 1

    # User later: "What UI theme do I prefer?"
    results = service.recall("What UI theme do I prefer?")
    assert len(results) > 0
    top_match = results[0]
    assert top_match.item.value == "dark"
    assert top_match.item.key == "ui.theme"


# Scenario 3: Transient command does NOT persist as permanent memory
def test_scenario_3_transient_command_not_persisted(memory_scenario_env):
    service, store, vector_store, _ = memory_scenario_env

    # User: "Open Spotify."
    saved = service.remember("Open Spotify.")
    assert saved is None
    assert store.count() == 0
    assert vector_store.count() == 0


# Scenario 4: Project fact persistence & recall
def test_scenario_4_main_project_buddy(memory_scenario_env):
    service, store, vector_store, _ = memory_scenario_env

    # User: "Remember that my main project is Buddy."
    saved = service.remember("Remember that my main project is Buddy.")
    assert saved is not None
    assert saved.key == "user.project"
    assert "Buddy" in saved.value

    # User later: "What is my main project?"
    results = service.recall("What is my main project?")
    assert len(results) > 0
    assert "Buddy" in results[0].item.value


# Scenario 5: Contradiction lifecycle (Coffee -> Tea)
def test_scenario_5_contradiction_lifecycle(memory_scenario_env):
    service, store, vector_store, _ = memory_scenario_env

    # User: "I prefer coffee."
    item1 = service.remember("I prefer coffee.")
    assert item1 is not None
    assert item1.value == "coffee"
    assert item1.status == MemoryStatus.ACTIVE

    # Later: "I prefer tea now."
    item2 = service.remember("I prefer tea now.")
    assert item2 is not None
    assert item2.value == "tea"
    assert item2.status == MemoryStatus.ACTIVE

    # Old item must be marked SUPERSEDED in SQLite
    old_db_item = store.get(item1.memory_id)
    assert old_db_item.status == MemoryStatus.SUPERSEDED
    assert old_db_item.superseded_by == item2.memory_id

    # Active recall must return tea, not coffee
    results = service.recall("What drink do I prefer?")
    assert len(results) > 0
    assert results[0].item.value == "tea"


# Scenario 6: Secret / API Key rejected and NEVER persisted or embedded
def test_scenario_6_secret_rejection(memory_scenario_env):
    service, store, vector_store, _ = memory_scenario_env

    # User: "Remember my API key is sk-abcdef1234567890abcdef1234567890"
    saved = service.remember("Remember my API key is sk-abcdef1234567890abcdef1234567890")
    assert saved is None
    assert store.count() == 0
    assert vector_store.count() == 0


# Scenario 7: Deletion / Forget workflow
def test_scenario_7_forget_workflow(memory_scenario_env):
    service, store, vector_store, _ = memory_scenario_env

    saved = service.remember("Remember that I prefer dark mode.")
    assert saved is not None
    assert vector_store.count() == 1

    # User forgets
    success = service.forget("ui.theme")
    assert success is True

    # Vector entry deleted
    assert vector_store.count() == 0

    # SQLite record soft-deleted
    db_item = store.get(saved.memory_id)
    assert db_item.status == MemoryStatus.DELETED

    # Semantic search cannot find it
    results = service.recall("theme preference")
    assert len(results) == 0


# Scenario 8: Vector index wipe and deterministic rebuild from SQLite
def test_scenario_8_vector_index_rebuild(memory_scenario_env):
    service, store, vector_store, _ = memory_scenario_env

    service.remember("Remember that I prefer dark mode.")
    service.remember("Remember that my main project is Buddy.")
    assert store.count(MemoryStatus.ACTIVE) == 2
    assert vector_store.count() == 2

    # Wipe vector index completely
    vector_store.clear()
    assert vector_store.count() == 0

    # Rebuild from SQLite
    rebuild_res = service.rebuild_index()
    assert rebuild_res["rebuilt_vectors"] == 2
    assert vector_store.count() == 2

    # Semantic recall works again
    results = service.recall("What is my project?")
    assert len(results) > 0
    assert "Buddy" in results[0].item.value


# Scenario 9: Safe fallback when vector retrieval is degraded
def test_scenario_9_vector_retrieval_failure_fallback(memory_scenario_env):
    service, store, vector_store, _ = memory_scenario_env

    # Save to SQLite
    store.insert(MemoryItem(
        memory_id="mem_stable",
        memory_type=MemoryType.FACT,
        key="user.location",
        value="Hyderabad",
        content="User location is Hyderabad",
    ))

    # Force vector search to fail by clearing vectors
    vector_store.clear()

    # Recall should safely fall back to structured search without crashing or fabricating
    results = service.recall("Hyderabad")
    assert len(results) > 0
    assert results[0].item.key == "user.location"
    assert results[0].item.value == "Hyderabad"


# Scenario 10: Task context embeddings remain isolated from long-term memory
def test_scenario_10_task_context_embedding_isolation(memory_scenario_env):
    service, store, vector_store, _ = memory_scenario_env

    class MockTask:
        task_id = "task_999"
        goal_id = "goal_1"
        session_id = "sess_1"
        objective = "Open Chrome and navigate to Google"
        current_state = "WAITING_FOR_USER"
        missing_inputs = []
        resolved_inputs = {}
        next_expected_input = ""
        expires_at = 9999999999.0

    task_index = TaskContextIndex.get_instance()
    task_index.index_task(MockTask(), generate_embed=False)

    # Verify task context is in TaskContextIndex
    assert "task_999" in task_index._in_memory

    # Verify task context NEVER leaked into persistent long-term memory
    assert store.get_by_key("task_999") is None
    assert store.count() == 0
    assert vector_store.count() == 0
