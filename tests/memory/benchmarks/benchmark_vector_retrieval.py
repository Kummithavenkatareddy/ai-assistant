"""
Performance Benchmark and Comparison Utility for Sam Memory Retrieval (R3.1).

Measures:
- Rebuild / indexing throughput across dataset scales (100, 1000, 10000 synthetic memories).
- Semantic query latency (p50, p95, p99).
- End-to-end MemoryService.recall() latency.
- Validates index consistency and capacity scaling under ChromaDB.
"""

import os
import sys
import time
import tempfile
import statistics
from typing import List, Dict, Any

# Ensure workspace root is on python path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))

from memory.models import MemoryItem, MemoryType, MemoryStatus
from memory.storage.sqlite_store import AuthoritativeMemoryStore
from memory.retrieval.vector_store import MemoryVectorStore
from memory.embeddings.embedding_provider import DefaultEmbeddingProvider
from memory.retrieval.hybrid_retriever import HybridMemoryRetriever
from memory.policy.memory_policy import MemoryPolicy
from memory.service.memory_service import MemoryService


def generate_synthetic_memories(count: int) -> List[MemoryItem]:
    """Generates synthetic memory records for benchmarking."""
    types = [MemoryType.PREFERENCE, MemoryType.FACT, MemoryType.PROJECT_FACT, MemoryType.ENTITY]
    topics = [
        ("ui.theme", "dark mode theme preference for desktop IDE and applications"),
        ("user.project", "primary active project is Buddy AI desktop assistant repository"),
        ("preference.beverage", "user prefers black coffee and occasionally green tea in morning"),
        ("user.location", "user currently lives and works in Hyderabad software district"),
        ("preference.editor", "favorite code editor is VS Code with customized keybindings"),
        ("preference.music", "loves instrumental synthwave and lo-fi jazz while programming"),
    ]

    items: List[MemoryItem] = []
    now = time.time()
    for i in range(count):
        key, desc = topics[i % len(topics)]
        mem_type = types[i % len(types)]
        item = MemoryItem(
            memory_id=f"bench_mem_{i:06d}",
            memory_type=mem_type,
            key=f"{key}.{i}",
            value=f"value_{i}",
            content=f"{desc} (sample #{i})",
            importance=5.0 + (i % 5),
            confidence=0.9 + ((i % 10) / 100.0),
            created_at=now - (i * 3600),
            updated_at=now - (i * 60),
            status=MemoryStatus.ACTIVE,
        )
        items.append(item)
    return items


def run_benchmark_scale(scale: int) -> Dict[str, Any]:
    """Runs end-to-end indexing and query benchmark for a specific scale."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        db_path = os.path.join(tmpdir, "bench_memory.db")
        chroma_dir = os.path.join(tmpdir, "chroma")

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

        memories = generate_synthetic_memories(scale)

        # 1. Authoritative SQLite insertion
        t0 = time.perf_counter()
        store.insert_batch(memories)
        sqlite_insert_duration = time.perf_counter() - t0

        # 2. Vector Index Rebuild
        t1 = time.perf_counter()
        rebuild_res = service.rebuild_index()
        index_rebuild_duration = time.perf_counter() - t1

        # 3. Query Latencies
        test_queries = [
            "What UI theme do I prefer?",
            "What is my main project?",
            "What beverage do I like in the morning?",
            "Where do I live?",
            "What editor keybindings do I use?",
            "What music do I listen to?",
        ]

        query_latencies_ms: List[float] = []
        recall_latencies_ms: List[float] = []

        # Warm up
        service.recall("warmup query")

        # Measure 50 query samples
        for i in range(50):
            q = test_queries[i % len(test_queries)]
            
            # Semantic search latency
            ts0 = time.perf_counter()
            v_res = vector_store.search_similarity(q, top_k=5)
            ts1 = time.perf_counter()
            query_latencies_ms.append((ts1 - ts0) * 1000.0)

            # End-to-end recall latency
            tr0 = time.perf_counter()
            r_res = service.recall(q, limit=5)
            tr1 = time.perf_counter()
            recall_latencies_ms.append((tr1 - tr0) * 1000.0)

        query_latencies_ms.sort()
        recall_latencies_ms.sort()

        p50_query = query_latencies_ms[int(len(query_latencies_ms) * 0.50)]
        p95_query = query_latencies_ms[int(len(query_latencies_ms) * 0.95)]
        p99_query = query_latencies_ms[int(len(query_latencies_ms) * 0.99)]

        p50_recall = recall_latencies_ms[int(len(recall_latencies_ms) * 0.50)]
        p95_recall = recall_latencies_ms[int(len(recall_latencies_ms) * 0.95)]
        p99_recall = recall_latencies_ms[int(len(recall_latencies_ms) * 0.99)]

        return {
            "scale": scale,
            "sqlite_insert_duration_s": round(sqlite_insert_duration, 4),
            "index_rebuild_duration_s": round(index_rebuild_duration, 4),
            "rebuilt_vectors": rebuild_res.get("rebuilt_vectors", 0),
            "vector_query_latency_ms": {
                "p50": round(p50_query, 2),
                "p95": round(p95_query, 2),
                "p99": round(p99_query, 2),
                "avg": round(statistics.mean(query_latencies_ms), 2),
            },
            "recall_latency_ms": {
                "p50": round(p50_recall, 2),
                "p95": round(p95_recall, 2),
                "p99": round(p99_recall, 2),
                "avg": round(statistics.mean(recall_latencies_ms), 2),
            },
        }


def test_benchmark_vector_retrieval_sanity():
    """Sanity test verifying that benchmarking executes reliably."""
    res = run_benchmark_scale(100)
    assert res["scale"] == 100
    assert res["rebuilt_vectors"] == 100
    assert res["vector_query_latency_ms"]["p50"] >= 0.0
    assert res["recall_latency_ms"]["p50"] >= 0.0


if __name__ == "__main__":
    print("Running ChromaDB Vector Retrieval Benchmarks...")
    for count in [100, 1000, 10000]:
        t_start = time.time()
        print(f"\n--- Benchmarking Scale: {count} Memories ---")
        metrics = run_benchmark_scale(count)
        print(f"SQLite Insert Duration: {metrics['sqlite_insert_duration_s']}s")
        print(f"Index Rebuild Duration: {metrics['index_rebuild_duration_s']}s")
        print(f"Vector Query Latency (p50 / p95 / p99): {metrics['vector_query_latency_ms']['p50']}ms / {metrics['vector_query_latency_ms']['p95']}ms / {metrics['vector_query_latency_ms']['p99']}ms")
        print(f"Recall() Latency (p50 / p95 / p99): {metrics['recall_latency_ms']['p50']}ms / {metrics['recall_latency_ms']['p95']}ms / {metrics['recall_latency_ms']['p99']}ms")
