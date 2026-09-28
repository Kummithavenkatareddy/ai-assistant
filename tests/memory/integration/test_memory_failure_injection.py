"""
Failure Injection and Resilience Tests for Sam Memory Subsystem (R3.1).

Verifies invariants under edge cases and error states:
- Chroma unavailable / broken initialization -> SQLite structured fallback works seamlessly.
- Missing vector / orphan vector -> validate_index() accurately detects inconsistency.
- Wrong dimension / version mismatch -> detected without mixing or corruption.
- Chroma write/delete failure -> SQLite remains authoritative source of truth.
- Corrupted Chroma directory -> clean deterministic rebuild restores index.
"""

import os
import shutil
import pytest
from unittest.mock import MagicMock, patch

from memory.models import MemoryItem, MemoryType, MemoryStatus
from memory.storage.sqlite_store import AuthoritativeMemoryStore
from memory.retrieval.vector_store import MemoryVectorStore
from memory.embeddings.embedding_provider import DefaultEmbeddingProvider
from memory.retrieval.hybrid_retriever import HybridMemoryRetriever
from memory.policy.memory_policy import MemoryPolicy
from memory.service.memory_service import MemoryService


@pytest.fixture
def failure_test_env(tmp_path):
    db_path = str(tmp_path / "fail_memory.db")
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
    return service, store, vector_store, chroma_dir


def test_chroma_unavailable_structured_fallback(failure_test_env):
    service, store, vector_store, _ = failure_test_env

    # Insert authoritative item into SQLite
    store.insert(MemoryItem(
        memory_id="mem_stable_1",
        memory_type=MemoryType.FACT,
        key="user.city",
        value="Hyderabad",
        content="User lives in Hyderabad",
    ))

    # Break Chroma collection reference
    vector_store._collection = None

    # Query should safely fallback to structured search without crashing
    results = service.recall("Hyderabad")
    assert len(results) > 0
    assert results[0].item.value == "Hyderabad"


def test_missing_and_orphan_vector_detection(failure_test_env):
    service, store, vector_store, _ = failure_test_env

    # Add memory in SQLite only (missing vector in Chroma)
    store.insert(MemoryItem(
        memory_id="mem_sql_only",
        memory_type=MemoryType.FACT,
        key="k1",
        value="v1",
        content="content 1",
    ))

    # Add vector in Chroma only (orphan vector)
    vector_store.add_or_update("mem_orphan", "Orphan content")

    val = vector_store.validate_consistency(["mem_sql_only"])
    assert val["is_consistent"] is False
    assert "mem_sql_only" in val["missing_vectors"]
    assert "mem_orphan" in val["orphan_vectors"]


def test_dimension_and_version_mismatch_detection(failure_test_env):
    service, store, vector_store, _ = failure_test_env

    store.insert(MemoryItem(
        memory_id="mem_mismatch",
        memory_type=MemoryType.FACT,
        key="k2",
        value="v2",
        content="content 2",
    ))
    # Insert vector with wrong dimension metadata
    vector_store.add_or_update(
        "mem_mismatch",
        "content 2",
        metadata={"dimension": 128, "embedding_version": "0.9.0"}
    )

    val = vector_store.validate_consistency(["mem_mismatch"])
    assert val["is_consistent"] is False
    assert "mem_mismatch" in val["dimension_mismatches"]
    assert "mem_mismatch" in val["version_mismatches"]


def test_chroma_write_failure_does_not_corrupt_sqlite(failure_test_env):
    service, store, vector_store, _ = failure_test_env

    # Mock Chroma upsert to throw an exception
    with patch.object(vector_store._collection, "upsert", side_effect=RuntimeError("Disk full")):
        saved = service.remember("Remember that I prefer dark mode.")
        # SQLite write must succeed despite Chroma failure
        assert saved is not None
        assert store.get(saved.memory_id) is not None
        assert store.get(saved.memory_id).value == "dark"


def test_corrupted_chroma_directory_recovery(failure_test_env):
    service, store, vector_store, chroma_dir = failure_test_env

    # Insert items
    service.remember("Remember that I prefer dark mode.")
    service.remember("Remember that my main project is Buddy.")
    assert store.count(MemoryStatus.ACTIVE) == 2

    # Clear vectors
    vector_store.clear()
    assert vector_store.count() == 0

    # Deterministic rebuild restores Chroma index
    rebuild_stats = service.rebuild_index()
    assert rebuild_stats["rebuilt_vectors"] == 2
    assert vector_store.count() == 2

    # Retrieval functions normally again
    results = service.recall("theme preference")
    assert len(results) > 0
    assert results[0].item.value == "dark"
