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

import re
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
        self.retriever = retriever or HybridMemoryRetriever(store=self.store, vector_store=self.vector_store)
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
        slot_hint: str = "",
    ) -> Optional[MemoryItem]:
        """
        Evaluates input against MemoryPolicy and persists into SQLite and VectorStore.
        Returns the created/updated MemoryItem or None if rejected/ignored/ambiguous.
        """
        self._last_policy_decision: Optional[MemoryPolicyDecision] = None
        norm_source = str(source or "USER_EXPLICIT").strip().upper()
        if norm_source in (
            "TOOL",
            "TOOL_OUTPUT",
            "WEB",
            "WEB_CONTENT",
            "DOCUMENT",
            "UNTRUSTED",
            "UNTRUSTED_WEB",
            "ASSISTANT",
        ):
            self._last_policy_decision = MemoryPolicyDecision(
                should_persist=False,
                action="IGNORE",
                reason=f"UNTRUSTED_SOURCE_BLOCKED:{norm_source}",
            )
            logger.warning(f"[MemoryService] Blocked memory write from untrusted source: {norm_source}")
            return None
        with self._lock:
            # Evaluate policy
            decision: MemoryPolicyDecision = self.policy.evaluate_input(text, user_id=user_id, slot_hint=slot_hint)
            self._last_policy_decision = decision

            if not decision.should_persist:
                logger.info(f"[MemoryService] Memory rejected or ignored by policy: {decision.reason}")
                return None

            target_type = memory_type or decision.memory_type
            target_key = key or decision.key
            content_to_save = decision.sanitized_content or text
            target_val = decision.value or content_to_save
            item_importance = importance if importance is not None else decision.importance

            if target_type == MemoryType.PREFERENCE or target_key:
                from memory.policy.memory_policy import validate_memory_mutation_fields  # noqa: PLC0415
                ok_mut, mut_reason, _, validated_val = validate_memory_mutation_fields(
                    operation="UPDATE",
                    slot=target_key or slot_hint,
                    value=target_val,
                    raw_statement=text,
                    memory_type=target_type,
                    allow_unkeyed_fact=(target_type == MemoryType.FACT and not target_key),
                )
                if not ok_mut:
                    self._last_policy_decision = MemoryPolicyDecision(
                        should_persist=False,
                        memory_type=target_type,
                        action="CLARIFY",
                        key="",
                        value="",
                        sanitized_content=text,
                        reason=mut_reason,
                    )
                    logger.info(f"[MemoryService] Pre-commit validator blocked mutation: {mut_reason}")
                    return None
                target_val = validated_val

            # Build MemoryItem (fail-safe if embedding metadata provider is degraded)
            emb_version = "degraded"
            try:
                meta = self.provider.get_metadata()
                emb_version = getattr(meta, "version", "1")
            except Exception as me:
                logger.warning(f"[MemoryService] Embedding metadata unavailable on remember: {me}")
            new_item = MemoryItem(
                memory_type=target_type,
                key=target_key,
                value=target_val,
                content=content_to_save,
                user_id=user_id,
                source=source,
                confidence=decision.confidence,
                importance=item_importance,
                status=MemoryStatus.ACTIVE,
                embedding_version=emb_version,
            )

            # Contradiction handling + Authoritative single-transaction SQLite commit
            superseded_old_id: Optional[str] = None
            if decision.action == "SUPERSEDE" and decision.existing_memory_id:
                try:
                    saved_item = self.store.replace_superseded_atomic(
                        old_memory_id=decision.existing_memory_id,
                        new_item=new_item,
                    )
                    superseded_old_id = decision.existing_memory_id
                except Exception as atomic_exc:
                    logger.error(
                        f"[MemoryService] Atomic supersede+insert failed (old record preserved ACTIVE): {atomic_exc}"
                    )
                    self._last_policy_decision = MemoryPolicyDecision(
                        should_persist=False,
                        memory_type=target_type,
                        action="REJECT",
                        key=target_key,
                        value=new_item.value,
                        reason=f"ATOMIC_REPLACEMENT_FAILED:{atomic_exc}",
                        existing_memory_id=decision.existing_memory_id,
                    )
                    return None
            else:
                try:
                    saved_item = self.store.insert(new_item)
                except Exception as ins_exc:
                    logger.error(f"[MemoryService] SQLite insert failed: {ins_exc}")
                    return None

            verified_item = self.store.get(saved_item.memory_id)
            if (
                verified_item is None
                or verified_item.status != MemoryStatus.ACTIVE
                or verified_item.key != target_key
            ):
                logger.error(f"[MemoryService] Authoritative read-back verification failed for {saved_item.memory_id}")
                return None

            if superseded_old_id:
                old_check = self.store.get(superseded_old_id)
                if old_check is None or old_check.status != MemoryStatus.SUPERSEDED:
                    logger.error(f"[MemoryService] Old memory '{superseded_old_id}' did not verify SUPERSEDED.")
                    return None
                try:
                    self.vector_store.delete(superseded_old_id)
                except Exception:
                    pass
                logger.info(f"[MemoryService] Superseded existing memory_id={superseded_old_id}")

            # 2. Update Vector Store (report degraded indexing explicitly if unavailable)
            vector_synced = False
            vector_error = ""
            try:
                self.vector_store.add_or_update(
                    memory_id=verified_item.memory_id,
                    text=verified_item.content,
                    metadata={
                        "memory_id": verified_item.memory_id,
                        "memory_type": verified_item.memory_type.value,
                        "status": verified_item.status.value,
                        "key": verified_item.key,
                        "user_id": verified_item.user_id,
                        "sensitivity": verified_item.sensitivity.value,
                        "entity_id": verified_item.entity_id or "",
                        "confidence": verified_item.confidence,
                        "importance": verified_item.importance,
                        "created_at": verified_item.created_at,
                        "updated_at": verified_item.updated_at,
                    }
                )
                vector_synced = True
            except Exception as e:
                vector_error = str(e)
                logger.warning(f"[MemoryService] Degraded vector indexing on remember (SQLite verified): {e}")

            verified_meta = dict(verified_item.metadata or {})
            verified_meta["sqlite_verified"] = True
            verified_meta["vector_synced"] = vector_synced
            if vector_error:
                verified_meta["vector_error"] = vector_error
            verified_item.metadata = verified_meta
            return verified_item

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

    def inspect_malformed_preference_keys(self, user_id: str = "default_user") -> List[Dict[str, Any]]:
        """Read-only inspection reporting malformed historical preference keys (never mutates DB)."""
        from memory.policy.memory_policy import infer_preference_slot_from_value  # noqa: PLC0415

        findings: List[Dict[str, Any]] = []
        active = self.store.list_active(memory_type=MemoryType.PREFERENCE, user_id=user_id, limit=500)
        for item in active:
            if not item.key.startswith("preference."):
                continue
            slug = item.key[len("preference.") :]
            inferred = infer_preference_slot_from_value(item.value or slug)
            if inferred is not None:
                expected_slot, _ = inferred
                expected_key = expected_slot if "." in expected_slot else f"preference.{expected_slot}"
                if item.key != expected_key and slug == (item.value or "").strip().lower().replace(" ", "_"):
                    findings.append(
                        {
                            "memory_id": item.memory_id,
                            "stored_key": item.key,
                            "expected_key": expected_key,
                            "value": item.value,
                        }
                    )
        return findings

    def forget_safe(
        self,
        identifier: str,
        *,
        slot_key: str = "",
        query: str = "",
        user_id: str = "default_user",
    ) -> Dict[str, Any]:
        """Resolves exact target record(s) before soft-deleting; refuses ambiguous/broad deletions."""
        from memory.policy.memory_policy import normalize_preference_slot  # noqa: PLC0415

        with self._lock:
            raw_id = (identifier or "").strip()
            target_items: List[MemoryItem] = []
            resolved_mode = "NONE"

            # 1. Direct memory_id
            existing = self.store.get(raw_id) if raw_id else None
            if existing and existing.status == MemoryStatus.ACTIVE:
                target_items = [existing]
                resolved_mode = "DIRECT_ID"

            # 2. Explicit key
            if not target_items:
                for cand_key in (slot_key, raw_id):
                    if cand_key:
                        by_key = self.store.get_by_key(cand_key, user_id=user_id)
                        if by_key and by_key.status == MemoryStatus.ACTIVE:
                            target_items = [by_key]
                            resolved_mode = "EXACT_KEY"
                            break

            # 3. Canonical normalized slot lookup
            if not target_items:
                forget_q = self.policy.parse_explicit_forget(query or raw_id) or (query or raw_id)
                clean_q = " ".join((forget_q or "").strip(" .?!").lower().split())
                ambiguous_bulk = bool(
                    re.search(
                        r"\b(?:all|everything|every|multiple|several|them|those|these|preferences|memories|records|test preferences?)\b",
                        clean_q,
                    )
                    and not any(alias in clean_q for alias in ("editor", "language", "theme", "beverage", "music", "style", "name", "project"))
                )
                norm_slot = normalize_preference_slot(clean_q)
                cand_slot_key = norm_slot if "." in norm_slot else (f"preference.{norm_slot}" if norm_slot else "")
                by_slot = self.store.get_by_key(cand_slot_key, user_id=user_id) if cand_slot_key else None
                if by_slot and by_slot.status == MemoryStatus.ACTIVE and not ambiguous_bulk:
                    target_items = [by_slot]
                    resolved_mode = "CANONICAL_SLOT"
                else:
                    active_all = self.store.list_active(user_id=user_id, limit=200)
                    if ambiguous_bulk:
                        return {
                            "status": "AMBIGUOUS",
                            "deleted": [],
                            "candidates": [
                                {"memory_id": it.memory_id, "key": it.key, "value": it.value}
                                for it in active_all[:5]
                            ],
                            "soft_deleted": False,
                        }
                    # Exact token/value match across active items only; clarify if >=2 unrelated records match
                    q_tokens = [t for t in clean_q.split() if len(t) > 2 and t not in ("the", "my", "for", "that", "about", "preference", "preferences", "memory")]
                    matched = [
                        it
                        for it in active_all
                        if q_tokens
                        and all(
                            (tok in (it.key or "").lower() or tok in (it.value or "").lower() or tok in (it.content or "").lower())
                            for tok in q_tokens
                        )
                    ]
                    distinct_keys = {(it.key or it.memory_id) for it in matched}
                    if len(matched) == 1 or (len(matched) > 1 and len(distinct_keys) == 1):
                        target_items = matched
                        resolved_mode = "EXACT_UNIQUE_MATCH"
                    elif len(distinct_keys) >= 2:
                        return {
                            "status": "AMBIGUOUS",
                            "deleted": [],
                            "candidates": [
                                {"memory_id": it.memory_id, "key": it.key, "value": it.value}
                                for it in matched[:5]
                            ],
                            "soft_deleted": False,
                        }
                    else:
                        return {"status": "NOT_FOUND", "deleted": [], "candidates": [], "soft_deleted": False}

            if not target_items:
                logger.info(f"[MemoryService] Forget command found no matching memory for: {identifier!r}")
                return {"status": "NOT_FOUND", "deleted": [], "candidates": [], "soft_deleted": False}

            deleted_records: List[Dict[str, Any]] = []
            vector_cleaned = True
            for item in target_items:
                mid = item.memory_id
                # 1. Authoritative SQLite soft-delete (preserves tombstone & history)
                self.store.delete(mid, hard=False)
                # 2. Vector index removal so stale records never rank again
                try:
                    self.vector_store.delete(mid)
                except Exception as e:
                    logger.warning(f"[MemoryService] Vector deletion error for memory_id={mid}: {e}")
                    vector_cleaned = False
                deleted_records.append(
                    {
                        "memory_id": mid,
                        "key": item.key,
                        "value": item.value,
                        "mode": resolved_mode,
                    }
                )

            return {
                "status": "DELETED",
                "deleted": deleted_records,
                "candidates": [],
                "soft_deleted": True,
                "vector_cleaned": vector_cleaned,
            }

    def forget(self, identifier: str, user_id: str = "default_user") -> bool:
        """
        Soft-deletes a strictly resolved active memory by ID, key, or canonical slot.
        Refuses unmatched or ambiguous multi-record deletions to protect unrelated records.
        """
        res = self.forget_safe(identifier, user_id=user_id)
        return res.get("status") == "DELETED"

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
