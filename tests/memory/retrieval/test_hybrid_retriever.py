"""
Tests for Hybrid Memory Retriever and Multi-factor Ranking (R3).
"""

import pytest
from memory.models import MemoryItem, MemoryType, MemoryStatus, SensitivityLevel
from memory.storage.sqlite_store import AuthoritativeMemoryStore
from memory.retrieval.vector_store import MemoryVectorStore
from memory.retrieval.hybrid_retriever import HybridMemoryRetriever, HybridRankingWeights
from memory.embeddings.embedding_provider import DefaultEmbeddingProvider


@pytest.fixture
def temp_retriever(tmp_path):
    db_path = str(tmp_path / "test_hybrid.db")
    provider = DefaultEmbeddingProvider(dimension=384, version="1.0.0")
    store = AuthoritativeMemoryStore(db_path=db_path)
    vector_store = MemoryVectorStore(db_path=db_path, embedding_provider=provider)

    retriever = HybridMemoryRetriever(
        store=store,
        vector_store=vector_store,
        weights=HybridRankingWeights(),
    )
    return retriever, store, vector_store


def test_hybrid_retrieval_exact_and_semantic(temp_retriever):
    retriever, store, vector_store = temp_retriever

    # Insert items
    item1 = store.insert(MemoryItem(
        memory_id="mem_1",
        memory_type=MemoryType.PREFERENCE,
        key="ui.theme",
        value="dark",
        content="User prefers dark theme",
        importance=8.0,
    ))
    vector_store.add_or_update(item1.memory_id, item1.content)

    item2 = store.insert(MemoryItem(
        memory_id="mem_2",
        memory_type=MemoryType.PROJECT_FACT,
        key="user.project",
        value="Buddy",
        content="Primary project is Buddy AI assistant",
        importance=9.0,
    ))
    vector_store.add_or_update(item2.memory_id, item2.content)

    # Search for theme
    results = retriever.search("What UI theme do I prefer?", top_k=2)
    assert len(results) > 0
    assert results[0].item.memory_id == "mem_1"
    assert results[0].final_score > 0.2

    citation = results[0].to_citation()
    assert citation["memory_id"] == "mem_1"
    assert citation["key"] == "ui.theme"


def test_hybrid_retrieval_filters_deleted_and_superseded(temp_retriever):
    retriever, store, vector_store = temp_retriever

    # Active item
    item_active = store.insert(MemoryItem(
        memory_id="mem_active",
        memory_type=MemoryType.PREFERENCE,
        key="drink",
        value="tea",
        content="User prefers tea",
        status=MemoryStatus.ACTIVE,
    ))
    vector_store.add_or_update(item_active.memory_id, item_active.content)

    # Superseded item
    item_old = store.insert(MemoryItem(
        memory_id="mem_old",
        memory_type=MemoryType.PREFERENCE,
        key="drink",
        value="coffee",
        content="User prefers coffee",
        status=MemoryStatus.SUPERSEDED,
    ))
    vector_store.add_or_update(item_old.memory_id, item_old.content)

    results = retriever.search("What drink do I like?", include_superseded=False)
    assert len(results) > 0
    assert all(r.item.status == MemoryStatus.ACTIVE for r in results)
    assert results[0].item.value == "tea"
