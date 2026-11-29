"""
Authoritative Memory Service for Sam (R3).

Central facade orchestrating:
1. SQLite Authoritative Structured Storage (AuthoritativeMemoryStore)
2. Semantic Vector Indexing (MemoryVectorStore)
3. Embedding Generation Boundary (BaseEmbeddingProvider)
4. Hybrid Retrieval & Multi-factor Ranking (HybridMemoryRetriever)
5. Memory Write Policy, Sanitization & Contradiction Resolution (MemoryPolicy)

Core Guarantees:
- SQLite is the sole source of truth.
- Vector index is always rebuildable from SQLite.
- Safe fallbacks: If vector index fails, structured retrieval prevents assistant crash.
- Sanitization: Sensitive tokens/keys are never persisted or embedded.
"""

from __future__ import annotations

import threading
import time
from typing import List, Dict, Any, Optional

from logs.logger import logger
from memory.models import (
    MemoryItem,
    MemorySearchResult,
    MemoryType,
    MemoryStatus,
    SensitivityLevel,
    MemoryPolicyDecision,
)
from memory.storage.sqlite_store import AuthoritativeMemoryStore, get_memory_store
from memory.retrieval.vector_store import MemoryVectorStore, get_vector_store
from memory.retrieval.hybrid_retriever import HybridMemoryRetriever, get_hybrid_retriever
from memory.embeddings.embedding_provider import BaseEmbeddingProvider, get_embedding_provider
from memory.policy.memory_policy import MemoryPolicy, get_memory_policy


class MemoryService:
    """
    Authoritative Memory Service facade.
    """

    _instance: Optional["MemoryService"] = None
    _lock = threading.Lock()

    def __init__(
        self,
        store: Optional[AuthoritativeMemoryStore] = None,
        vector_store: Optional[MemoryVectorStore] = None,
        embedding_provider: Optional[BaseEmbeddingProvider] = None,
        retriever: Optional[HybridMemoryRetriever] = None,
        policy: Optional[MemoryPolicy] = None,
    ) -> None:
        self.store = store or get_memory_store()
        self.vector_store = vector_store or get_vector_store()
        self.provider = embedding_provider or get_embedding_provider()
        self.retriever = retriever or get_hybrid_retriever()
        self.policy = policy or get_memory_policy()
        self._lock = threading.RLock()

    @classmethod
    def get_instance(cls) -> "MemoryService":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset_instance(cls, target_db_path: Optional[str] = None) -> None:
        """Resets MemoryService singleton cleanly (optionally scoped to target_db_path)."""
        with cls._lock:
            if cls._instance is not None and target_db_path is not None:
                import os as _os
                cur_path = getattr(getattr(cls._instance, "store", None), "db_path", None)
                if cur_path and _os.path.abspath(str(cur_path)) != _os.path.abspath(str(target_db_path)):
                    return
            cls._instance = None

    def remember(
        self,
        text: str,
        memory_type: Optional[MemoryType] = None,
        key: str = "",
        user_id: str = "default_user",
        source: str = "USER_EXPLICIT",
        importance: Optional[float] = None,
    ) -> Optional[MemoryItem]:
        """
        Evaluates input against MemoryPolicy and persists into SQLite and VectorStore.
        Returns the created/updated MemoryItem or None if rejected/ignored.
        """
        with self._lock:
            # Evaluate policy
            decision: MemoryPolicyDecision = self.policy.evaluate_input(text, user_id=user_id)

            if not decision.should_persist:
                logger.info(f"[MemoryService] Memory rejected or ignored by policy: {decision.reason}")
                return None

            target_type = memory_type or decision.memory_type
            target_key = key or decision.key
            content_to_save = decision.sanitized_content or text
            item_importance = importance if importance is not None else decision.importance

            # Build MemoryItem
            meta = self.provider.get_metadata()
            new_item = MemoryItem(
                memory_type=target_type,
                key=target_key,
                value=decision.value or content_to_save,
                content=content_to_save,
                user_id=user_id,
                source=source,
                confidence=decision.confidence,
                importance=item_importance,
                status=MemoryStatus.ACTIVE,
                embedding_version=meta.version,
            )

            # Contradiction handling
            if decision.action == "SUPERSEDE" and decision.existing_memory_id:
                # Mark old item as superseded
                self.store.mark_superseded(
                    old_memory_id=decision.existing_memory_id,
                    new_memory_id=new_item.memory_id
                )
                # Keep superseded vector or remove it so active dominates
                logger.info(f"[MemoryService] Superseded existing memory_id={decision.existing_memory_id}")

            # 1. Authoritative insert into SQLite
            saved_item = self.store.insert(new_item)

            # 2. Update Vector Store
            try:
                self.vector_store.add_or_update(
                    memory_id=saved_item.memory_id,
                    text=saved_item.content,
                    metadata={
                        "memory_id": saved_item.memory_id,
                        "memory_type": saved_item.memory_type.value,
                        "status": saved_item.status.value,
                        "key": saved_item.key,
                        "user_id": saved_item.user_id,
                        "sensitivity": saved_item.sensitivity.value,
                        "entity_id": saved_item.entity_id or "",
                        "confidence": saved_item.confidence,
                        "importance": saved_item.importance,
                        "created_at": saved_item.created_at,
                        "updated_at": saved_item.updated_at,
                    }
                )
            except Exception as e:
                logger.warning(f"[MemoryService] Non-fatal vector index error on remember: {e}")

            return saved_item

    def recall(
        self,
        query: str,
        memory_type: Optional[MemoryType] = None,
        user_id: str = "default_user",
        limit: int = 5,
        min_relevance: float = 0.20,
    ) -> List[MemorySearchResult]:
        """
        Recalls persistent memories relevant to the query via Hybrid Retrieval.
        Falls back to structured search if vector search encounters issues.
        """
        try:
            return self.retriever.search(
                query=query,
                memory_type=memory_type,
                user_id=user_id,
                min_relevance=min_relevance,
                top_k=limit,
            )
        except Exception as e:
            logger.error(f"[MemoryService] Hybrid retrieval failed, falling back to structured: {e}")
            structured_items = self.store.search_structured(
                query=query,
                memory_type=memory_type,
                user_id=user_id,
                limit=limit,
            )
            return [
                MemorySearchResult(
                    item=it,
                    structured_score=0.8,
                    final_score=0.8,
                    match_reasons=["fallback_structured_search"],
                )
                for it in structured_items
            ]

    def forget(self, identifier: str, user_id: str = "default_user") -> bool:
        """
        Deletes a memory by ID, Key, or semantic match.
        Authoritatively removes/deactivates from SQLite and deletes vector entry.
        """
        with self._lock:
            target_ids: List[str] = []

            # Check if identifier is direct memory_id
            existing = self.store.get(identifier)
            if existing:
                target_ids.append(existing.memory_id)
            else:
                # Check by key
                by_key = self.store.get_by_key(identifier, user_id=user_id)
                if by_key:
                    target_ids.append(by_key.memory_id)
                else:
                    # Check forget parsing from policy
                    forget_query = self.policy.parse_explicit_forget(identifier) or identifier
                    # Search candidates
                    search_res = self.recall(forget_query, user_id=user_id, limit=3, min_relevance=0.30)
                    for r in search_res:
                        target_ids.append(r.item.memory_id)

            if not target_ids:
                logger.info(f"[MemoryService] Forget command found no matching memory for: {identifier!r}")
                return False

            success = True
            for mid in target_ids:
                # 1. Authoritative SQLite soft-delete
                self.store.delete(mid, hard=False)
                # 2. Vector index removal
                try:
                    self.vector_store.delete(mid)
                except Exception as e:
                    logger.warning(f"[MemoryService] Vector deletion error for memory_id={mid}: {e}")
                    success = False

            return success

    def get(self, memory_id: str) -> Optional[MemoryItem]:
        """Retrieves a single memory item by ID."""
        return self.store.get(memory_id)

    def update(self, item: MemoryItem) -> MemoryItem:
        """Updates a memory item in both SQLite and VectorStore."""
        with self._lock:
            updated = self.store.update(item)
            try:
                self.vector_store.add_or_update(
                    memory_id=updated.memory_id,
                    text=updated.content,
                    metadata={
                        "memory_id": updated.memory_id,
                        "memory_type": updated.memory_type.value,
                        "status": updated.status.value,
                        "key": updated.key,
                        "user_id": updated.user_id,
                        "sensitivity": updated.sensitivity.value,
                        "entity_id": updated.entity_id or "",
                        "confidence": updated.confidence,
                        "importance": updated.importance,
                        "created_at": updated.created_at,
                        "updated_at": updated.updated_at,
                    }
                )
            except Exception as e:
                logger.warning(f"[MemoryService] Vector update error: {e}")
            return updated

    def list_active(
        self,
        memory_type: Optional[MemoryType] = None,
        user_id: Optional[str] = None,
        limit: int = 100,
    ) -> List[MemoryItem]:
        """Lists active memories."""
        return self.store.list_active(memory_type=memory_type, user_id=user_id, limit=limit)

    def validate_index(self) -> Dict[str, Any]:
        """Validates consistency between SQLite records and VectorStore index."""
        with self._lock:
            active_items = self.store.list_active(limit=10000)
            active_ids = [it.memory_id for it in active_items]
            return self.vector_store.validate_consistency(active_ids)

    def rebuild_index(self) -> Dict[str, Any]:
        """
        Full rebuild of the semantic vector index directly from authoritative SQLite records.
        """
        with self._lock:
            start_time = time.time()
            logger.info("[MemoryService] Starting full vector index rebuild from SQLite...")

            # 1. Clear vector store
            cleared_count = self.vector_store.clear()

            # 2. Fetch all valid memories from SQLite
            memories = self.store.list_all_for_rebuild()
            indexed_count = 0
            failed_count = 0

            # 3. Batch re-embed and insert memories into Chroma
            batch_items = [
                {
                    "memory_id": mem.memory_id,
                    "text": mem.content,
                    "metadata": {
                        "memory_id": mem.memory_id,
                        "memory_type": mem.memory_type.value,
                        "status": mem.status.value,
                        "key": mem.key,
                        "user_id": mem.user_id,
                        "sensitivity": mem.sensitivity.value,
                        "entity_id": mem.entity_id or "",
                        "confidence": mem.confidence,
                        "importance": mem.importance,
                        "created_at": mem.created_at,
                        "updated_at": mem.updated_at,
                    },
                }
                for mem in memories
            ]
            indexed_count = self.vector_store.add_batch(batch_items, batch_size=500)
            failed_count = len(memories) - indexed_count

            duration = time.time() - start_time
            logger.info(f"[MemoryService] Rebuild complete: {indexed_count} indexed, {failed_count} failed in {duration:.2f}s")

            # 4. Consistency check
            active_items = self.store.list_active(limit=10000)
            validation = self.vector_store.validate_consistency([it.memory_id for it in active_items])

            return {
                "cleared_vectors": cleared_count,
                "rebuilt_vectors": indexed_count,
                "failed_vectors": failed_count,
                "duration_seconds": round(duration, 3),
                "consistency": validation,
            }

    def health_check(self) -> Dict[str, Any]:
        """Performs health check on memory storage, vector index, and embedding provider."""
        try:
            sqlite_count = self.store.count()
            vector_count = self.vector_store.count()
            meta = self.provider.get_metadata()
            return {
                "status": "HEALTHY",
                "sqlite_records": sqlite_count,
                "indexed_vectors": vector_count,
                "embedding_model": meta.model_name,
                "embedding_dimension": meta.dimension,
                "embedding_version": meta.version,
            }
        except Exception as e:
            return {
                "status": "DEGRADED",
                "error": str(e),
            }


def get_memory_service() -> MemoryService:
    return MemoryService.get_instance()
