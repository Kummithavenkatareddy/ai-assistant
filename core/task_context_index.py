"""
Task Context Index & Local Semantic Retrieval for Sam.

Maintains compact semantic representations and embeddings for active/resumable
task contexts, enabling semantic continuation matching without making vector search
the sole routing authority.

Key Guarantees:
- Purely local / SQLite-compatible.
- Non-blocking and fail-safe: embedding generation failures gracefully degrade to empty/neutral.
- Only active, resumable tasks from the same session participate in continuation matching.
- Does NOT embed raw audio or unparsed VAD frames.
"""

import json
import time
import threading
from typing import Optional, Dict, Any, List, Tuple
from logs.logger import logger


def cosine_similarity(a: List[float], b: List[float]) -> float:
    """Calculates cosine similarity between two float vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(x * x for x in b) ** 0.5
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class TaskContextIndex:
    """Thread-safe index for task context embeddings and semantic matching."""

    _instance: Optional["TaskContextIndex"] = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._entries_lock = threading.Lock()
        # In-memory store: task_id -> {goal_id, session_id, embedding, text, updated_at, expires_at, state}
        self._in_memory: Dict[str, Dict[str, Any]] = {}
        self._init_db()

    @classmethod
    def get_instance(cls) -> "TaskContextIndex":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def _init_db(self) -> None:
        """Initializes the sqlite table if memory manager is available."""
        try:
            from memory.memory_manager import get_memory
            db = get_memory()._db
            with db.conn() as c:
                c.execute("""
                    CREATE TABLE IF NOT EXISTS task_context_embeddings (
                        task_id TEXT PRIMARY KEY,
                        goal_id TEXT,
                        session_id TEXT,
                        embedding TEXT,
                        task_state TEXT,
                        objective TEXT,
                        next_expected_input TEXT,
                        updated_at REAL,
                        expires_at REAL
                    )
                """)
        except Exception as e:
            logger.debug(f"[TaskContextIndex] SQLite table init skipped / in-memory fallback active: {e}")

    def build_semantic_text(self, task_context: Any) -> str:
        """
        Creates a compact semantic representation of the task context.
        Private memory clarification contexts exclude raw transcripts/values.
        """
        wf_type = str(getattr(task_context, "workflow_type", "") or "").upper()
        goal_id = str(getattr(task_context, "goal_id", "") or "")
        is_private_mem = (
            wf_type == "MEMORY_CLARIFICATION"
            or goal_id.startswith("mem_clar_")
            or bool(getattr(task_context, "is_private_memory", False))
        )
        objective = (
            getattr(task_context, "objective", "")
            or getattr(task_context, "original_request", "")
            or getattr(task_context, "goal_text", "")
            or ""
        )
        state = getattr(task_context, "current_state", "") or getattr(task_context, "status", "")
        missing = getattr(task_context, "missing_inputs", []) or getattr(task_context, "missing_slots", [])
        resolved = getattr(task_context, "resolved_inputs", {}) or getattr(task_context, "known_entities", {})
        next_exp = getattr(task_context, "next_expected_input", "") or getattr(task_context, "waiting_for", "")

        if is_private_mem:
            safe_op = ""
            safe_slot = ""
            if isinstance(resolved, dict):
                safe_op = str(resolved.get("intended_operation") or "")
                safe_slot = str(resolved.get("candidate_slot") or "")
            parts = [f"Objective: private memory clarification ({safe_op or 'UPDATE'})"]
            if state:
                parts.append(f"State: {state}")
            if safe_slot:
                parts.append(f"Category: {safe_slot}")
            if missing:
                parts.append(f"Missing: {', '.join(missing)}")
            return ". ".join(parts) + "."

        parts = [f"Objective: {objective}"]
        if state:
            parts.append(f"State: {state}")
        if resolved:
            parts.append(f"Resolved: {resolved}")
        if missing:
            parts.append(f"Missing: {', '.join(missing)}")
        if next_exp:
            parts.append(f"Waiting for: {next_exp}")

        return ". ".join(parts) + "."

    @staticmethod
    def _embed_locally(text: str) -> List[float]:
        """Generates deterministic local embeddings without invoking cloud providers."""
        try:
            from memory.embeddings.embedding_provider import get_embedding_provider
            return get_embedding_provider().embed_text(text)
        except Exception:
            return []

    def index_task(self, task_context: Any, generate_embed: bool = True) -> None:
        """
        Indexes a task context with its compact semantic text and local embedding.
        Never sends pending clarification or private memory data to cloud embeddings.
        """
        task_id = getattr(task_context, "task_id", "") or f"task_{getattr(task_context, 'goal_id', 'unknown')[:8]}"
        goal_id = getattr(task_context, "goal_id", "") or task_id
        session_id = getattr(task_context, "session_id", "default_session")
        state = getattr(task_context, "current_state", "WAITING_FOR_USER") or getattr(task_context, "status", "WAITING_FOR_USER")
        wf_type = str(getattr(task_context, "workflow_type", "") or "").upper()
        is_private_mem = wf_type == "MEMORY_CLARIFICATION" or goal_id.startswith("mem_clar_")
        objective = (
            "Clarify private memory preference"
            if is_private_mem
            else (getattr(task_context, "objective", "") or getattr(task_context, "original_request", ""))
        )
        next_input = getattr(task_context, "next_expected_input", "") or getattr(task_context, "waiting_for", "")
        expires_at = getattr(task_context, "expires_at", time.time() + 300.0)

        semantic_text = self.build_semantic_text(task_context)
        embedding: List[float] = []

        if generate_embed:
            try:
                embedding = self._embed_locally(semantic_text)
            except Exception as e:
                logger.debug(f"[TaskContextIndex] Failed to generate local embedding for task {task_id}: {e}")
                embedding = []

        entry = {
            "task_id": task_id,
            "goal_id": goal_id,
            "session_id": session_id,
            "embedding": embedding,
            "text": semantic_text,
            "state": state,
            "objective": objective,
            "next_expected_input": next_input,
            "updated_at": time.time(),
            "expires_at": expires_at,
        }

        with self._entries_lock:
            self._in_memory[task_id] = entry

        # Update SQLite in background
        try:
            from memory.memory_manager import get_memory
            db = get_memory()._db
            with db.conn() as c:
                c.execute("""
                    INSERT OR REPLACE INTO task_context_embeddings
                    (task_id, goal_id, session_id, embedding, task_state, objective, next_expected_input, updated_at, expires_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    task_id, goal_id, session_id,
                    json.dumps(embedding), state, objective, next_input,
                    time.time(), expires_at
                ))
        except Exception:
            pass

    def remove_task(self, task_id: str) -> None:
        """Removes a task from the index upon completion/cancellation."""
        with self._entries_lock:
            self._in_memory.pop(task_id, None)
        try:
            from memory.memory_manager import get_memory
            db = get_memory()._db
            with db.conn() as c:
                c.execute("DELETE FROM task_context_embeddings WHERE task_id = ?", (task_id,))
        except Exception:
            pass

    def compute_semantic_similarity(self, query_text: str, candidate_task: Any) -> float:
        """
        Computes semantic similarity score [0.0, 1.0] between a user input and candidate task context.
        Uses cached task embedding if available, or falls back to lexical/token overlap if embeddings fail.
        """
        if not query_text or not query_text.strip():
            return 0.0

        clean_q = query_text.strip()
        task_id = getattr(candidate_task, "task_id", "") or f"task_{getattr(candidate_task, 'goal_id', 'unknown')[:8]}"

        entry = None
        with self._entries_lock:
            entry = self._in_memory.get(task_id)

        task_embed = entry.get("embedding", []) if entry else []

        # 1. Local vector cosine similarity if embedding is present
        if task_embed:
            try:
                q_embed = self._embed_locally(clean_q)
                if q_embed:
                    sim = cosine_similarity(q_embed, task_embed)
                    return max(0.0, min(1.0, sim))
            except Exception as e:
                logger.debug(f"[TaskContextIndex] Vector similarity calculation fallback: {e}")

        # 2. Deterministic semantic token / context overlap fallback
        semantic_text = entry.get("text") if entry else self.build_semantic_text(candidate_task)
        words_q = set(re_tokenize(clean_q.lower()))
        words_ctx = set(re_tokenize(semantic_text.lower()))

        if not words_q or not words_ctx:
            return 0.0

        common = words_q.intersection(words_ctx)
        # Jaccard / containment score
        overlap = len(common) / max(1, len(words_q))
        return min(1.0, overlap * 0.8)

    def search_candidates(
        self,
        query: str,
        session_id: str = "default_session",
        limit: int = 3,
        threshold: float = 0.5
    ) -> List[Tuple[str, float]]:
        """
        Retrieves top candidate active task IDs ordered by semantic similarity.
        """
        if not query:
            return []

        now = time.time()
        active_entries = []
        with self._entries_lock:
            for tid, entry in self._in_memory.items():
                if entry["expires_at"] > now and entry["session_id"] == session_id:
                    if entry["state"] in ("WAITING_FOR_USER", "WAITING", "WAITING_CONFIRMATION", "PAUSED"):
                        active_entries.append(entry)

        if not active_entries:
            return []

        results = []
        for entry in active_entries:
            sim = 0.0
            task_embed = entry.get("embedding", [])
            if task_embed:
                try:
                    q_embed = self._embed_locally(query)
                    if q_embed:
                        sim = cosine_similarity(q_embed, task_embed)
                except Exception:
                    pass
            if sim == 0.0:
                # Fallback token overlap
                words_q = set(re_tokenize(query.lower()))
                words_ctx = set(re_tokenize(entry["text"].lower()))
                common = words_q.intersection(words_ctx)
                sim = len(common) / max(1, len(words_q)) * 0.8

            if sim >= threshold:
                results.append((entry["task_id"], sim))

        results.sort(key=lambda x: x[1], reverse=True)
        return results[:limit]


def re_tokenize(text: str) -> List[str]:
    """Simple regex word tokenizer."""
    import re
    return re.findall(r'\b[a-zA-Z0-9_]+\b', text)


def get_task_context_index() -> TaskContextIndex:
    return TaskContextIndex.get_instance()
