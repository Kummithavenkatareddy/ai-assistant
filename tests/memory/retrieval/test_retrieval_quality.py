"""
Retrieval Quality Evaluation Test Suite for Sam Memory Retrieval (R3.1).

Covers all 10 standard retrieval quality cases:
1. Exact preference match
2. Paraphrased preference
3. Project-related query
4. Entity-related query
5. Location-related query
6. Unrelated query (should return 0 candidates above min_relevance)
7. Superseded memory (filtered out / heavily penalized)
8. Archived memory (penalized, below active)
9. Deleted memory (strictly excluded)
10. Conflicting structured vs semantic candidates (resolved cleanly)
"""

import pytest
from memory.models import MemoryItem, MemoryType, MemoryStatus, SensitivityLevel
from memory.storage.sqlite_store import AuthoritativeMemoryStore
from memory.retrieval.vector_store import MemoryVectorStore
from memory.retrieval.hybrid_retriever import HybridMemoryRetriever
from memory.embeddings.embedding_provider import DefaultEmbeddingProvider
from memory.policy.memory_policy import MemoryPolicy
from memory.service.memory_service import MemoryService


@pytest.fixture
def quality_eval_env(tmp_path):
    db_path = str(tmp_path / "eval_memory.db")
    chroma_dir = str(tmp_path / "chroma")
    provider = DefaultEmbeddingProvider(dimension=384, version="1.0.0")
    store = AuthoritativeMemoryStore(db_path=db_path)
    vector_store = MemoryVectorStore(persist_directory=chroma_dir, embedding_provider=provider)
    retriever = HybridMemoryRetriever(store=store, vector_store=vector_store)
    policy = MemoryPolicy(store=store)
    service = MemoryService(
        store=store,
        vector_store=vector_store,
        embedding_provider=provider,
        retriever=retriever,
        policy=policy,
    )
    return service, store, vector_store


# Case 1: Exact preference match
def test_quality_case_1_exact_preference_match(quality_eval_env):
    service, _, _ = quality_eval_env
    service.remember("Remember that I prefer dark mode.")
    results = service.recall("ui.theme")
    assert len(results) > 0
    assert results[0].item.key == "ui.theme"
    assert results[0].item.value == "dark"


# Case 2: Paraphrased preference match
def test_quality_case_2_paraphrased_preference(quality_eval_env):
    service, _, _ = quality_eval_env
    service.remember("Remember that I prefer dark mode.")
    results = service.recall("What visual color theme do I like on my screen?")
    assert len(results) > 0
    assert results[0].item.value == "dark"


# Case 3: Project-related query
def test_quality_case_3_project_query(quality_eval_env):
    service, _, _ = quality_eval_env
    service.remember("Remember that my main project is Buddy.")
    results = service.recall("What is my primary development repository?")
    assert len(results) > 0
    assert "Buddy" in results[0].item.value


# Case 4: Entity-related query
def test_quality_case_4_entity_query(quality_eval_env):
    service, store, vector_store = quality_eval_env
    item = store.insert(MemoryItem(
        memory_id="mem_ent_1",
        memory_type=MemoryType.ENTITY,
        key="contact.rahul",
        value="Rahul Sharma (Backend Engineer)",
        content="Rahul Sharma is a Backend Engineer colleague",
    ))
    vector_store.add_or_update(item.memory_id, item.content)

    results = service.recall("Who is Rahul?")
    assert len(results) > 0
    assert results[0].item.memory_id == "mem_ent_1"


# Case 5: Location-related query
def test_quality_case_5_location_query(quality_eval_env):
    service, store, vector_store = quality_eval_env
    item = store.insert(MemoryItem(
        memory_id="mem_loc_1",
        memory_type=MemoryType.FACT,
        key="user.city",
        value="Hyderabad",
        content="User lives in Hyderabad software city",
    ))
    vector_store.add_or_update(item.memory_id, item.content)

    results = service.recall("Where am I based?")
    assert len(results) > 0
    assert results[0].item.value == "Hyderabad"


# Case 6: Unrelated query returns no false positives above threshold
def test_quality_case_6_unrelated_query(quality_eval_env):
    service, _, _ = quality_eval_env
    service.remember("Remember that I prefer dark mode.")
    results = service.recall("quantum physics black hole thermodynamics", min_relevance=0.45)
    assert len(results) == 0


# Case 7: Superseded memory is excluded from active recall
def test_quality_case_7_superseded_memory_exclusion(quality_eval_env):
    service, store, _ = quality_eval_env
    service.remember("I prefer coffee.")
    service.remember("I prefer tea now.")

    results = service.recall("What drink do I prefer?")
    assert len(results) > 0
    assert results[0].item.value == "tea"
    assert results[0].item.status == MemoryStatus.ACTIVE


# Case 8: Archived memory is penalized and ranked below active memories
def test_quality_case_8_archived_memory_ranking(quality_eval_env):
    service, store, vector_store = quality_eval_env
    active_item = store.insert(MemoryItem(
        memory_id="mem_act",
        memory_type=MemoryType.FACT,
        key="topic.active",
        value="Active machine learning research",
        content="Active machine learning research",
        status=MemoryStatus.ACTIVE,
    ))
    vector_store.add_or_update(active_item.memory_id, active_item.content)

    archived_item = store.insert(MemoryItem(
        memory_id="mem_arch",
        memory_type=MemoryType.FACT,
        key="topic.archived",
        value="Old machine learning research archive",
        content="Old machine learning research archive",
        status=MemoryStatus.ARCHIVED,
    ))
    vector_store.add_or_update(archived_item.memory_id, archived_item.content)

    results = service.recall("machine learning research", limit=2)
    assert len(results) > 0
    assert results[0].item.memory_id == "mem_act"


# Case 9: Deleted memory is never returned
def test_quality_case_9_deleted_memory_never_returned(quality_eval_env):
    service, _, _ = quality_eval_env
    service.remember("Remember that I prefer dark mode.")
    service.forget("ui.theme")

    results = service.recall("dark mode")
    assert len(results) == 0


# Case 10: Conflicting structured vs semantic candidates
def test_quality_case_10_conflicting_candidates_resolution(quality_eval_env):
    service, store, vector_store = quality_eval_env
    # Add structured exact match with lower confidence
    store.insert(MemoryItem(
        memory_id="mem_low_conf",
        memory_type=MemoryType.PREFERENCE,
        key="editor.theme",
        value="solarized",
        content="Solarized theme",
        confidence=0.3,
        importance=2.0,
    ))
    vector_store.add_or_update("mem_low_conf", "Solarized theme")

    # Add high confidence active match
    store.insert(MemoryItem(
        memory_id="mem_high_conf",
        memory_type=MemoryType.PREFERENCE,
        key="editor.theme",
        value="monokai",
        content="Monokai dark theme preferred",
        confidence=1.0,
        importance=9.0,
    ))
    vector_store.add_or_update("mem_high_conf", "Monokai dark theme preferred")

    results = service.recall("editor.theme")
    assert len(results) > 0
    # Higher confidence and importance candidate must win
    assert results[0].item.value == "monokai"
