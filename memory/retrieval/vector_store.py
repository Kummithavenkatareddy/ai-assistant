"""
Persistent Vector Store for Sam Semantic Memory using ChromaDB (R3.1).

Core Architecture:
- Local persistent Chroma vector database layer for semantic persistent memory retrieval.
- Pure rebuildable index: All vector records can be completely regenerated
  from authoritative SQLite records at any time.
- Persistence directory: database/chroma/
- Thread-safe, provides cosine similarity search, metadata filtering,
  index validation, and repair/rebuild operations.
- Does not depend upward on Orchestrator or UI.
"""

from __future__ import annotations

import os
import threading
import time
from typing import List, Dict, Any, Optional, Tuple

import chromadb
from chromadb.config import Settings
from logs.logger import logger
from memory.models import EmbeddingMetadata, MemoryItem, MemoryStatus
from memory.embeddings.embedding_provider import (
    BaseEmbeddingProvider,
    get_embedding_provider,
    cosine_similarity,
    normalize_vector,
)

COLLECTION_NAME = "persistent_memories"


class MemoryVectorStore:
    """
    Thread-safe persistent vector storage and search engine for long-term memory.
    Backed by local ChromaDB PersistentClient.
    """

    _instance: Optional["MemoryVectorStore"] = None
    _lock = threading.Lock()

    def __init__(
        self,
        persist_directory: Optional[str] = None,
        embedding_provider: Optional[BaseEmbeddingProvider] = None,
        db_path: Optional[str] = None,
    ) -> None:
        from persistence.database import resolve_vector_store_directory
        self.persist_directory = resolve_vector_store_directory(
            explicit_dir=persist_directory,
            db_path=db_path,
        )
        os.makedirs(self.persist_directory, exist_ok=True)
        self._provider = embedding_provider or get_embedding_provider()
        self._lock = threading.RLock()
        self._client: Optional[chromadb.ClientAPI] = None
        self._collection = None
        self._bootstrap()

    @classmethod
    def get_instance(
        cls,
        persist_directory: Optional[str] = None,
        embedding_provider: Optional[BaseEmbeddingProvider] = None,
        db_path: Optional[str] = None,
    ) -> "MemoryVectorStore":
        from persistence.database import resolve_vector_store_directory
        target_dir = resolve_vector_store_directory(explicit_dir=persist_directory, db_path=db_path)
        with cls._lock:
            if cls._instance is None or (persist_directory is None and db_path is None and cls._instance.persist_directory != target_dir):
                cls._instance = cls(target_dir, embedding_provider, db_path=None)
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Resets singleton for test isolation."""
        with cls._lock:
            cls._instance = None

    def _bootstrap(self) -> None:
        """Initializes the Chroma persistent client and memory collection."""
        with self._lock:
            try:
                self._client = chromadb.PersistentClient(
                    path=self.persist_directory,
                    settings=Settings(anonymized_telemetry=False),
                )
                self._collection = self._client.get_or_create_collection(
                    name=COLLECTION_NAME,
                    metadata={"hnsw:space": "cosine"},
                )
                logger.info(f"[VectorStore] ChromaDB initialized at {self.persist_directory} (collection={COLLECTION_NAME})")
            except Exception as e:
                logger.error(f"[VectorStore] Failed to initialize ChromaDB at {self.persist_directory}: {e}")
                self._collection = None

    def add_or_update(
        self,
        memory_id: str,
        text: str,
        embedding: Optional[List[float]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """Generates (or accepts) an embedding and upserts into Chroma collection."""
        if not memory_id or not text:
            return False

        meta = self._provider.get_metadata()
        if embedding is None or len(embedding) != meta.dimension:
            embedding = self._provider.embed_text(text)

        norm_emb = normalize_vector(embedding)
        now = time.time()

        item_meta: Dict[str, Any] = {
            "memory_id": memory_id,
            "embedding_version": meta.version,
            "model_name": meta.model_name,
            "dimension": meta.dimension,
            "updated_at": now,
        }
        if metadata:
            for k, v in metadata.items():
                if v is not None and isinstance(v, (str, int, float, bool)):
                    item_meta[k] = v

        with self._lock:
            if self._collection is None:
                self._bootstrap()
            if self._collection is None:
                logger.error(f"[VectorStore] ChromaDB collection unavailable for memory_id={memory_id}")
                return False

            try:
                self._collection.upsert(
                    ids=[memory_id],
                    embeddings=[norm_emb],
                    documents=[text],
                    metadatas=[item_meta],
                )
                logger.debug(f"[VectorStore] Upserted Chroma vector for memory_id={memory_id}")
                return True
            except Exception as e:
                logger.error(f"[VectorStore] Failed to upsert vector into Chroma for memory_id={memory_id}: {e}")
                return False

    def add_batch(
        self,
        items: List[Dict[str, Any]],
        batch_size: int = 500,
    ) -> int:
        """
        Upserts multiple memories into Chroma in efficient batches.
        items: list of dicts with 'memory_id', 'text', 'embedding' (optional), 'metadata' (optional).
        """
        if not items:
            return 0

        meta = self._provider.get_metadata()
        now = time.time()
        indexed_count = 0

        with self._lock:
            if self._collection is None:
                self._bootstrap()
            if self._collection is None:
                logger.error("[VectorStore] Chroma collection unavailable for batch upsert")
                return 0

            for i in range(0, len(items), batch_size):
                chunk = items[i:i + batch_size]
                ids: List[str] = []
                embeddings: List[List[float]] = []
                documents: List[str] = []
                metadatas: List[Dict[str, Any]] = []

                for it in chunk:
                    mid = it.get("memory_id", "")
                    txt = it.get("text", "")
                    if not mid or not txt:
                        continue

                    emb = it.get("embedding")
                    if emb is None or len(emb) != meta.dimension:
                        emb = self._provider.embed_text(txt)
                    norm_emb = normalize_vector(emb)

                    item_meta: Dict[str, Any] = {
                        "memory_id": mid,
                        "embedding_version": meta.version,
                        "model_name": meta.model_name,
                        "dimension": meta.dimension,
                        "updated_at": now,
                    }
                    extra_meta = it.get("metadata")
                    if extra_meta and isinstance(extra_meta, dict):
                        for k, v in extra_meta.items():
                            if v is not None and isinstance(v, (str, int, float, bool)):
                                item_meta[k] = v

                    ids.append(mid)
                    embeddings.append(norm_emb)
                    documents.append(txt)
                    metadatas.append(item_meta)

                if ids:
                    try:
                        self._collection.upsert(
                            ids=ids,
                            embeddings=embeddings,
                            documents=documents,
                            metadatas=metadatas,
                        )
                        indexed_count += len(ids)
                    except Exception as e:
                        logger.error(f"[VectorStore] Failed batch upsert of {len(ids)} items: {e}")

            logger.info(f"[VectorStore] Batch upserted {indexed_count} vectors into Chroma")
            return indexed_count

    def delete(self, memory_id: str) -> bool:
        """Removes a vector index entry for a deleted memory."""
        if not memory_id:
            return False

        with self._lock:
            if self._collection is None:
                return False
            try:
                # Check if item exists before deleting
                existing = self._collection.get(ids=[memory_id])
                if not existing or not existing.get("ids"):
                    return False
                self._collection.delete(ids=[memory_id])
                logger.info(f"[VectorStore] Deleted Chroma vector for memory_id={memory_id}")
                return True
            except Exception as e:
                logger.warning(f"[VectorStore] Error deleting vector from Chroma for memory_id={memory_id}: {e}")
                return False

    def clear(self) -> int:
        """Clears all vector entries (used before full rebuild)."""
        with self._lock:
            if self._client is None:
                return 0
            try:
                count = self.count()
                self._client.delete_collection(name=COLLECTION_NAME)
                self._collection = self._client.get_or_create_collection(
                    name=COLLECTION_NAME,
                    metadata={"hnsw:space": "cosine"},
                )
                logger.info(f"[VectorStore] Cleared Chroma collection ({count} vectors removed)")
                return count
            except Exception as e:
                logger.error(f"[VectorStore] Error clearing Chroma collection: {e}")
                return 0

    def get_vector(self, memory_id: str) -> Optional[List[float]]:
        """Retrieves raw vector for a memory_id."""
        with self._lock:
            if self._collection is None:
                return None
            try:
                res = self._collection.get(ids=[memory_id], include=["embeddings"])
                embeddings = res.get("embeddings")
                if embeddings is not None and len(embeddings) > 0:
                    return list(embeddings[0])
            except Exception as e:
                logger.warning(f"[VectorStore] Failed to get vector for memory_id={memory_id}: {e}")
        return None

    def search_similarity(
        self,
        query_text: str,
        candidate_ids: Optional[List[str]] = None,
        min_similarity: float = 0.05,
        top_k: int = 10,
    ) -> List[Tuple[str, float]]:
        """
        Searches Chroma index for cosine similarity to query_text.
        Returns list of (memory_id, similarity_score) sorted descending.
        """
        if not query_text or not query_text.strip():
            return []

        query_emb = normalize_vector(self._provider.embed_text(query_text))

        with self._lock:
            if self._collection is None:
                return []
            try:
                count = self.count()
                if count == 0:
                    return []

                n_results = min(top_k * 2, count)
                where_filter = None
                if candidate_ids is not None:
                    if not candidate_ids:
                        return []
                    where_filter = {"memory_id": {"$in": candidate_ids}} if len(candidate_ids) > 1 else {"memory_id": candidate_ids[0]}

                res = self._collection.query(
                    query_embeddings=[query_emb],
                    n_results=n_results,
                    where=where_filter,
                    include=["distances", "metadatas"],
                )

                results: List[Tuple[str, float]] = []
                ids_list = res.get("ids", [[]])[0]
                distances_list = res.get("distances", [[]])[0]
                metadatas_list = res.get("metadatas", [[]])[0] if res.get("metadatas") else [{}] * len(ids_list)

                meta = self._provider.get_metadata()

                for mid, dist, m in zip(ids_list, distances_list, metadatas_list):
                    # Check dimension & version if metadata present
                    if m and m.get("dimension") and int(m["dimension"]) != meta.dimension:
                        continue
                    # In Chroma with cosine space, distance = 1 - cosine_similarity
                    sim = max(-1.0, min(1.0, 1.0 - float(dist)))
                    if sim >= min_similarity:
                        results.append((mid, sim))

                results.sort(key=lambda x: x[1], reverse=True)
                return results[:top_k]
            except Exception as e:
                logger.error(f"[VectorStore] Chroma query error: {e}")
                return []

    def validate_consistency(self, sqlite_active_ids: List[str]) -> Dict[str, Any]:
        """
        Checks consistency between authoritative SQLite IDs and indexed Chroma vector IDs.
        Detects: missing vectors, orphan vectors, dimension mismatches, version mismatches.
        """
        meta = self._provider.get_metadata()
        active_set = set(sqlite_active_ids)

        with self._lock:
            if self._collection is None:
                return {
                    "is_consistent": False,
                    "error": "Chroma collection unavailable",
                    "total_sqlite_active": len(active_set),
                    "total_vectors": 0,
                    "missing_vector_count": len(active_set),
                    "orphan_vector_count": 0,
                    "dimension_mismatch_count": 0,
                    "version_mismatch_count": 0,
                    "missing_vectors": list(active_set),
                    "orphan_vectors": [],
                    "dimension_mismatches": [],
                    "version_mismatches": [],
                }

            try:
                res = self._collection.get(include=["metadatas", "embeddings"])
                chroma_ids = res.get("ids", [])
                chroma_metas = res.get("metadatas", [])
                chroma_embs = res.get("embeddings", [])
            except Exception as e:
                logger.error(f"[VectorStore] Failed to retrieve Chroma records for validation: {e}")
                return {
                    "is_consistent": False,
                    "error": str(e),
                    "total_sqlite_active": len(active_set),
                    "total_vectors": 0,
                    "missing_vector_count": len(active_set),
                    "orphan_vector_count": 0,
                    "dimension_mismatch_count": 0,
                    "version_mismatch_count": 0,
                    "missing_vectors": list(active_set),
                    "orphan_vectors": [],
                    "dimension_mismatches": [],
                    "version_mismatches": [],
                }

        vector_set = set(chroma_ids)
        missing_vectors = list(active_set - vector_set)
        orphan_vectors = list(vector_set - active_set)
        dimension_mismatches: List[str] = []
        version_mismatches: List[str] = []

        actual_metas = chroma_metas if (chroma_metas is not None and len(chroma_metas) > 0) else [{}] * len(chroma_ids)
        actual_embs = chroma_embs if (chroma_embs is not None and len(chroma_embs) > 0) else [[]] * len(chroma_ids)
        meta_map = {mid: m for mid, m in zip(chroma_ids, actual_metas)}
        emb_map = {mid: emb for mid, emb in zip(chroma_ids, actual_embs)}

        for mid in (active_set & vector_set):
            m = meta_map.get(mid) or {}
            emb = emb_map.get(mid)
            dim = int(m.get("dimension", len(emb) if emb is not None else meta.dimension))
            ver = m.get("embedding_version", meta.version)

            if dim != meta.dimension:
                dimension_mismatches.append(mid)
            if ver != meta.version:
                version_mismatches.append(mid)

        is_consistent = (
            len(missing_vectors) == 0
            and len(orphan_vectors) == 0
            and len(dimension_mismatches) == 0
            and len(version_mismatches) == 0
        )

        return {
            "is_consistent": is_consistent,
            "total_sqlite_active": len(active_set),
            "total_vectors": len(vector_set),
            "missing_vector_count": len(missing_vectors),
            "orphan_vector_count": len(orphan_vectors),
            "dimension_mismatch_count": len(dimension_mismatches),
            "version_mismatch_count": len(version_mismatches),
            "missing_vectors": missing_vectors,
            "orphan_vectors": orphan_vectors,
            "dimension_mismatches": dimension_mismatches,
            "version_mismatches": version_mismatches,
        }

    def count(self) -> int:
        """Returns total count of indexed vectors in Chroma collection."""
        with self._lock:
            if self._collection is None:
                return 0
            try:
                return self._collection.count()
            except Exception as e:
                logger.warning(f"[VectorStore] Error counting Chroma collection: {e}")
                return 0

    def get_collection_stats(self) -> Dict[str, Any]:
        """Returns diagnostic statistics about the Chroma vector index."""
        with self._lock:
            meta = self._provider.get_metadata()
            return {
                "engine": "chromadb",
                "collection_name": COLLECTION_NAME,
                "persist_directory": self.persist_directory,
                "count": self.count(),
                "embedding_model": meta.model_name,
                "embedding_dimension": meta.dimension,
                "embedding_version": meta.version,
            }


def get_vector_store() -> MemoryVectorStore:
    return MemoryVectorStore.get_instance()
