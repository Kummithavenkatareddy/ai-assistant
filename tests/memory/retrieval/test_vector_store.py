"""
Tests for Chroma-backed Memory Vector Store (R3.1).
"""

import pytest
from memory.retrieval.vector_store import MemoryVectorStore
from memory.embeddings.embedding_provider import DefaultEmbeddingProvider


@pytest.fixture
def temp_vector_store(tmp_path):
    chroma_dir = str(tmp_path / "chroma")
    provider = DefaultEmbeddingProvider(dimension=384, version="1.0.0")
    store = MemoryVectorStore(persist_directory=chroma_dir, embedding_provider=provider)
    return store


def test_vector_store_add_and_search(temp_vector_store):
    temp_vector_store.add_or_update("mem_1", "I prefer dark mode UI theme")
    temp_vector_store.add_or_update("mem_2", "I love drinking coffee in the morning")
    temp_vector_store.add_or_update("mem_3", "My primary project is Buddy")

    results = temp_vector_store.search_similarity("dark theme preference", top_k=2)
    assert len(results) > 0
    top_id, top_score = results[0]
    assert top_id == "mem_1"
    assert top_score > 0.1


def test_vector_store_delete(temp_vector_store):
    temp_vector_store.add_or_update("mem_1", "I prefer dark mode UI")
    assert temp_vector_store.count() == 1

    deleted = temp_vector_store.delete("mem_1")
    assert deleted is True
    assert temp_vector_store.count() == 0

    results = temp_vector_store.search_similarity("dark mode")
    assert len(results) == 0


def test_vector_store_get_vector_and_stats(temp_vector_store):
    temp_vector_store.add_or_update("mem_1", "I prefer dark mode UI")
    vec = temp_vector_store.get_vector("mem_1")
    assert vec is not None
    assert len(vec) == 384

    stats = temp_vector_store.get_collection_stats()
    assert stats["engine"] == "chromadb"
    assert stats["count"] == 1
    assert stats["embedding_dimension"] == 384


def test_vector_store_validate_consistency(temp_vector_store):
    temp_vector_store.add_or_update("mem_1", "Memory 1")
    temp_vector_store.add_or_update("mem_2", "Memory 2")

    # Consistent state
    val = temp_vector_store.validate_consistency(["mem_1", "mem_2"])
    assert val["is_consistent"] is True

    # Missing vector in store
    val_missing = temp_vector_store.validate_consistency(["mem_1", "mem_2", "mem_3"])
    assert val_missing["is_consistent"] is False
    assert "mem_3" in val_missing["missing_vectors"]

    # Orphan vector in store
    val_orphan = temp_vector_store.validate_consistency(["mem_1"])
    assert val_orphan["is_consistent"] is False
    assert "mem_2" in val_orphan["orphan_vectors"]
