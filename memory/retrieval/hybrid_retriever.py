"""
Hybrid Memory Retriever for Sam Persistent Memory (R3).

Combines:
1. Exact structured key lookups
2. Structured keyword / token matching
3. Semantic vector similarity search via MemoryVectorStore
4. Multi-factor ranking: Semantic Relevance + Structured Relevance + Importance + Confidence + Recency - Lifecycle Penalties
5. Bounded outputs, provenance citations, and explainable match reasons.
"""

from __future__ import annotations

import re
import time
import math
from dataclasses import dataclass
from typing import List, Dict, Any, Optional, Set

from logs.logger import logger
from memory.models import (
    MemoryItem,
    MemorySearchResult,
    MemoryType,
    MemoryStatus,
    SensitivityLevel,
)
from memory.storage.sqlite_store import AuthoritativeMemoryStore, get_memory_store
from memory.retrieval.vector_store import MemoryVectorStore, get_vector_store


@dataclass
class HybridRankingWeights:
    """Configurable weights for multi-factor hybrid memory ranking."""
    semantic_weight: float = 0.50
    structured_weight: float = 0.30
    importance_weight: float = 0.10
    confidence_weight: float = 0.10
    recency_half_life_days: float = 30.0
    recency_max_bonus: float = 0.05
    superseded_penalty: float = 0.80
    archived_penalty: float = 0.30


class HybridMemoryRetriever:
    """
    Unified hybrid retrieval engine for persistent memory.
    Ensures explainable, bounded, deterministic memory retrieval.
    """

    def __init__(
        self,
        store: Optional[AuthoritativeMemoryStore] = None,
        vector_store: Optional[MemoryVectorStore] = None,
        weights: Optional[HybridRankingWeights] = None,
    ) -> None:
        self.store = store or get_memory_store()
        self.vector_store = vector_store or get_vector_store()
        self.weights = weights or HybridRankingWeights()

    def _compute_recency_bonus(self, updated_at: float) -> float:
        """Calculates decay-based recency bonus [0.0, recency_max_bonus]."""
        now = time.time()
        age_seconds = max(0.0, now - updated_at)
        age_days = age_seconds / 86400.0
        decay = math.exp(-0.693 * (age_days / self.weights.recency_half_life_days))
        return self.weights.recency_max_bonus * decay

    def search(
        self,
        query: str,
        memory_type: Optional[MemoryType] = None,
        user_id: str = "default_user",
        min_relevance: float = 0.15,
        top_k: int = 5,
        include_superseded: bool = False,
        max_sensitivity: SensitivityLevel = SensitivityLevel.CONFIDENTIAL,
    ) -> List[MemorySearchResult]:
        """
        Executes hybrid memory search across SQLite structured records and vector embeddings.
        """
        clean_query = (query or "").strip()
        if not clean_query:
            return []

        candidates: Dict[str, MemoryItem] = {}
        semantic_scores: Dict[str, float] = {}
        structured_scores: Dict[str, float] = {}
        match_reasons: Dict[str, List[str]] = {}

        # Tokenize query for multi-token structured lookup
        tokens = [t.lower() for t in re.findall(r"\b[a-z0-9_]+\b", clean_query) if len(t) > 2]

        # 1. Structured Exact & Substring Search via SQLite
        try:
            # Query with full string
            structured_items = self.store.search_structured(
                query=clean_query,
                memory_type=memory_type,
                user_id=user_id,
                limit=top_k * 3,
            )
            # Also query with key tokens
            for tok in tokens[:3]:
                tok_items = self.store.search_structured(
                    query=tok,
                    memory_type=memory_type,
                    user_id=user_id,
                    limit=top_k,
                )
                for it in tok_items:
                    if it.memory_id not in [x.memory_id for x in structured_items]:
                        structured_items.append(it)

            clean_q_lower = clean_query.lower()
            for item in structured_items:
                candidates[item.memory_id] = item
                if item.key.lower() == clean_q_lower:
                    s_score = 1.0
                    reason = f"exact_key_match({item.key})"
                elif item.key.lower() in clean_q_lower or clean_q_lower in item.key.lower():
                    s_score = 0.85
                    reason = f"key_substring_match({item.key})"
                elif any(tok in item.content.lower() or tok in item.key.lower() or tok in item.value.lower() for tok in tokens):
                    s_score = 0.70
                    reason = "token_keyword_match"
                else:
                    s_score = 0.50
                    reason = "partial_match"

                structured_scores[item.memory_id] = s_score
                match_reasons.setdefault(item.memory_id, []).append(reason)
        except Exception as e:
            logger.warning(f"[HybridRetriever] Structured search error: {e}")

        # 2. Semantic Vector Similarity Search via Vector Store (degrades cleanly to SQLite structured search)
        vector_degraded = False
        try:
            vector_results = self.vector_store.search_similarity(
                query_text=clean_query,
                min_similarity=0.05,
                top_k=top_k * 4,
            )
            for mem_id, sim in vector_results:
                semantic_scores[mem_id] = sim
                match_reasons.setdefault(mem_id, []).append(f"semantic_similarity({sim:.3f})")
                if mem_id not in candidates:
                    item = self.store.get(mem_id)
                    if item:
                        candidates[mem_id] = item
        except Exception as e:
            vector_degraded = True
            logger.warning(f"[HybridRetriever] Vector similarity search fallback (degraded structured mode): {e}")

        # 3. Filter and Rank Candidates
        allowed_sensitivities: Set[SensitivityLevel] = {
            SensitivityLevel.PUBLIC,
            SensitivityLevel.INTERNAL,
        }
        if max_sensitivity in (SensitivityLevel.CONFIDENTIAL, SensitivityLevel.RESTRICTED):
            allowed_sensitivities.add(SensitivityLevel.CONFIDENTIAL)

        filtered_results: List[MemorySearchResult] = []
        eff_sem_w = 0.0 if vector_degraded else self.weights.semantic_weight
        eff_struct_w = (self.weights.structured_weight + self.weights.semantic_weight) if vector_degraded else self.weights.structured_weight

        for mem_id, item in candidates.items():
            if item.user_id != user_id:
                continue

            if memory_type and item.memory_type != memory_type:
                continue

            if item.sensitivity not in allowed_sensitivities:
                continue

            if item.status == MemoryStatus.DELETED:
                continue

            if not include_superseded and item.status == MemoryStatus.SUPERSEDED:
                continue

            s_sem = semantic_scores.get(mem_id, 0.0)
            s_struct = structured_scores.get(mem_id, 0.0)

            base_score = (
                (eff_sem_w * s_sem) +
                (eff_struct_w * s_struct) +
                (self.weights.importance_weight * (item.importance / 10.0)) +
                (self.weights.confidence_weight * item.confidence)
            )
            if vector_degraded:
                match_reasons.setdefault(mem_id, []).append("degraded_structured_only")

            recency_bonus = self._compute_recency_bonus(item.updated_at)
            score = base_score + recency_bonus

            if item.status == MemoryStatus.SUPERSEDED:
                score -= self.weights.superseded_penalty
                match_reasons.setdefault(mem_id, []).append("penalty_superseded")
            elif item.status == MemoryStatus.ARCHIVED:
                score -= self.weights.archived_penalty
                match_reasons.setdefault(mem_id, []).append("penalty_archived")

            score = max(0.0, min(1.0, score))

            if score >= min_relevance:
                res = MemorySearchResult(
                    item=item,
                    semantic_score=s_sem,
                    structured_score=s_struct,
                    final_score=score,
                    match_reasons=match_reasons.get(mem_id, []),
                )
                filtered_results.append(res)

        # 4. Sort descending by final score
        filtered_results.sort(key=lambda r: r.final_score, reverse=True)

        # 5. Deduplicate and take top_k
        final_list: List[MemorySearchResult] = []
        seen_keys: Set[str] = set()

        for res in filtered_results:
            key_id = f"{res.item.memory_type.value}:{res.item.key or res.item.content}"
            if key_id in seen_keys:
                continue
            seen_keys.add(key_id)
            final_list.append(res)
            if len(final_list) >= top_k:
                break

        return final_list


def get_hybrid_retriever() -> HybridMemoryRetriever:
    return HybridMemoryRetriever()
