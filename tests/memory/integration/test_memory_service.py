"""
Integration Tests for Authoritative Memory Service (R3).
"""

import pytest
from memory.models import MemoryItem, MemoryType, MemoryStatus
from memory.storage.sqlite_store import AuthoritativeMemoryStore
from memory.retrieval.vector_store import MemoryVectorStore
from memory.retrieval.hybrid_retriever import HybridMemoryRetriever
from memory.embeddings.embedding_provider import DefaultEmbeddingProvider
from memory.policy.memory_policy import MemoryPolicy
from memory.service.memory_service import MemoryService


@pytest.fixture
def custom_memory_service(tmp_path):
    db_path = str(tmp_path / "integration_memory.db")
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
    return service, store, vector_store


def test_memory_service_remember_and_recall(custom_memory_service):
    service, store, vector_store = custom_memory_service

    saved = service.remember("Remember that I prefer dark mode")
    assert saved is not None
    assert saved.key == "ui.theme"
    assert saved.status == MemoryStatus.ACTIVE

    # Vector store must have index
    assert vector_store.count() == 1

    # Recall via semantic similarity
    results = service.recall("What visual theme do I like?")
    assert len(results) > 0
    assert results[0].item.key == "ui.theme"
    assert results[0].item.value == "dark"


def test_memory_service_rebuild_index_from_authoritative_sqlite(custom_memory_service):
    service, store, vector_store = custom_memory_service

    # Insert multiple items directly into SQLite
    store.insert(MemoryItem(
        memory_id="mem_101",
        memory_type=MemoryType.FACT,
        key="user.city",
        value="Hyderabad",
        content="User lives in Hyderabad",
    ))
    store.insert(MemoryItem(
        memory_id="mem_102",
        memory_type=MemoryType.PREFERENCE,
        key="ui.font",
        value="Inter",
        content="User prefers Inter font",
    ))

    # Clear vectors completely to simulate index loss
    vector_store.clear()
    assert vector_store.count() == 0

    # Rebuild
    rebuild_stats = service.rebuild_index()
    assert rebuild_stats["rebuilt_vectors"] == 2
    assert vector_store.count() == 2

    # Consistency must be valid
    validation = service.validate_index()
    assert validation["is_consistent"] is True


def test_memory_service_forget(custom_memory_service):
    service, store, vector_store = custom_memory_service

    saved = service.remember("Remember that I prefer dark mode")
    assert saved is not None
    assert vector_store.count() == 1

    # Forget by key
    forgotten = service.forget("ui.theme")
    assert forgotten is True

    # Vector index must be removed
    assert vector_store.count() == 0

    # SQLite record must be marked DELETED
    item = store.get(saved.memory_id)
    assert item.status == MemoryStatus.DELETED

    # Semantic recall must not return it
    results = service.recall("theme preference")
    assert len(results) == 0


def test_memory_service_health_check(custom_memory_service):
    service, _, _ = custom_memory_service
    health = service.health_check()
    assert health["status"] == "HEALTHY"
    assert "sqlite_records" in health
    assert "indexed_vectors" in health
    assert health["embedding_dimension"] == 384
