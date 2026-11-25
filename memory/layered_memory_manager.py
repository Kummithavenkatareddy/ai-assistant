"""
Layered Memory Manager for Sam.
memory/layered_memory_manager.py

Orchestrates the 5 explicit memory layers with selective context retrieval:
1. Conversation Session Memory
2. Task Working Memory (AUTHORITATIVE)
3. Episodic Memory
4. Semantic Memory
5. User Preference Memory

Guarantees:
- Selective context injection: never dumps entire database into prompts.
- Unrelated memories are strictly excluded based on intent, tool, and entity matching.
- Episodic memory captures experience but NEVER overrides current observed state.
- Task Working Memory is authoritative and projected from SQLite TaskStateStore.
- Vector store is strictly optional/rebuildable, SQLite is authoritative.
"""

from __future__ import annotations

import os
import re
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Optional, Dict, Any, List, Set, Tuple, TYPE_CHECKING

from logs.logger import logger
from contracts.task_state import CanonicalTaskState

if TYPE_CHECKING:
    from core.task_state_store import TaskStateStore
from memory.memory_layers import (
    MemoryLayerType,
    MemoryLayerSpec,
    ALL_MEMORY_LAYER_SPECS,
    ConversationSessionMemory,
    TaskWorkingMemory,
    EpisodicMemoryRecord,
    SemanticMemoryRecord,
    UserPreferenceMemoryRecord,
    CONVERSATION_SESSION_SPEC,
    TASK_WORKING_SPEC,
    EPISODIC_SPEC,
    SEMANTIC_SPEC,
    USER_PREFERENCE_SPEC,
    PER_RECORD_EPISODIC_CHARS,
    PER_RECORD_SEMANTIC_CHARS,
    PER_RECORD_PREFERENCE_CHARS,
)

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DEFAULT_DB_PATH = os.path.join(_REPO_ROOT, "database", "memory.db")


class MemoryContextBundle:
    """
    Selective memory context assembled for a specific reasoning step or prompt.
    Enforces per-section and overall character budget caps.
    """

    def __init__(
        self,
        task_working_memory: Optional[TaskWorkingMemory] = None,
        conversation_memory: Optional[ConversationSessionMemory] = None,
        episodic_memories: Optional[List[EpisodicMemoryRecord]] = None,
        semantic_memories: Optional[List[SemanticMemoryRecord]] = None,
        user_preferences: Optional[List[UserPreferenceMemoryRecord]] = None,
        max_total_chars: int = 4000,
    ) -> None:
        self.task_working_memory = task_working_memory
        self.conversation_memory = conversation_memory
        self.episodic_memories = episodic_memories or []
        self.semantic_memories = semantic_memories or []
        self.user_preferences = user_preferences or []
        self.max_total_chars = max_total_chars

    def to_prompt_context(self) -> str:
        """
        Renders structured prompt context string within selective budgets.
        Guarantees that total length does not exceed max_total_chars.

        G8 Budget Hierarchy:
          per-record bound (format_for_prompt(max_chars=PER_RECORD_*))
              ↓
          category collection slice (SPEC.max_prompt_size_chars)
              ↓
          aggregate budget (self.max_total_chars)
        """
        blocks: List[str] = []
        current_len = 0

        # 1. Authoritative Task Working Memory (highest priority, max 2500 chars)
        if self.task_working_memory:
            task_str = self.task_working_memory.format_for_prompt(TASK_WORKING_SPEC.max_prompt_size_chars)
            if task_str:
                blocks.append(task_str)
                current_len += len(task_str) + 2

        # 2. User Preferences (strictly relevant only, max 500 chars)
        # G8: each preference is individually bounded to PER_RECORD_PREFERENCE_CHARS
        if self.user_preferences:
            pref_lines = ["[Relevant User Preferences]"]
            for p in self.user_preferences:
                # Per-record bound applied before aggregation
                line = p.format_for_prompt(max_chars=PER_RECORD_PREFERENCE_CHARS)
                if line and not line.isspace():
                    pref_lines.append(line)
            if len(pref_lines) > 1:
                pref_str = "\n".join(pref_lines)[:USER_PREFERENCE_SPEC.max_prompt_size_chars]
                if current_len + len(pref_str) <= self.max_total_chars:
                    blocks.append(pref_str)
                    current_len += len(pref_str) + 2

        # 3. Relevant Domain / Semantic Knowledge (max 800 chars)
        # G8: each semantic record is individually bounded to PER_RECORD_SEMANTIC_CHARS
        if self.semantic_memories:
            sem_lines = ["[Relevant Domain Knowledge]"]
            for s in self.semantic_memories:
                # Per-record bound applied before aggregation
                line = s.format_for_prompt(max_chars=PER_RECORD_SEMANTIC_CHARS)
                if line and not line.isspace():
                    sem_lines.append(line)
            if len(sem_lines) > 1:
                sem_str = "\n".join(sem_lines)[:SEMANTIC_SPEC.max_prompt_size_chars]
                if current_len + len(sem_str) <= self.max_total_chars:
                    blocks.append(sem_str)
                    current_len += len(sem_str) + 2

        # 4. Relevant Past Episodes (reference only, never overrides state, max 800 chars)
        # G8: each episodic record is individually bounded to PER_RECORD_EPISODIC_CHARS
        if self.episodic_memories:
            ep_lines = ["[Similar Past Experience (Reference Only - Do Not Override Current State)]"]
            for ep in self.episodic_memories:
                # Per-record bound applied before aggregation
                line = ep.format_for_prompt(max_chars=PER_RECORD_EPISODIC_CHARS)
                if line and not line.isspace():
                    ep_lines.append(line)
            if len(ep_lines) > 1:
                ep_str = "\n".join(ep_lines)[:EPISODIC_SPEC.max_prompt_size_chars]
                if current_len + len(ep_str) <= self.max_total_chars:
                    blocks.append(ep_str)
                    current_len += len(ep_str) + 2

        # 5. Recent Conversation Turns (max 1000 chars)
        if self.conversation_memory:
            conv_str = self.conversation_memory.format_for_prompt(CONVERSATION_SESSION_SPEC.max_prompt_size_chars)
            if conv_str and current_len + len(conv_str) <= self.max_total_chars:
                blocks.append(conv_str)

        return "\n\n".join(blocks)


class LayeredMemoryManager:
    """
    Authoritative Manager providing CRUD, selective retrieval, and prompt injection
    across the 5 explicit memory layers.
    """
    _instance: Optional["LayeredMemoryManager"] = None
    _lock = threading.Lock()

    def __init__(
        self,
        db_path: Optional[str] = None,
        task_store: Optional[TaskStateStore] = None,
    ) -> None:
        self.db_path = db_path or _DEFAULT_DB_PATH
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._db_lock = threading.RLock()
        if task_store is None:
            from core.task_state_store import get_task_state_store
            task_store = get_task_state_store(self.db_path)
        self._task_store = task_store
        self._bootstrap()

    @classmethod
    def get_instance(
        cls,
        db_path: Optional[str] = None,
        task_store: Optional[TaskStateStore] = None,
    ) -> "LayeredMemoryManager":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls(db_path, task_store)
            return cls._instance

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _bootstrap(self) -> None:
        """Initializes tables for conversation sessions, episodic, semantic, and user preferences."""
        with self._db_lock:
            with self._conn() as conn:
                conn.executescript("""
                    CREATE TABLE IF NOT EXISTS conversation_sessions (
                        session_id       TEXT PRIMARY KEY,
                        conversation_id  TEXT NOT NULL DEFAULT '',
                        active_topic     TEXT NOT NULL DEFAULT 'General',
                        user_mood        TEXT NOT NULL DEFAULT 'neutral',
                        turns            TEXT NOT NULL DEFAULT '[]',
                        last_active_at   REAL NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_conv_sess_id
                        ON conversation_sessions(session_id);

                    CREATE TABLE IF NOT EXISTS episodic_memories (
                        episode_id           TEXT PRIMARY KEY,
                        task_type            TEXT NOT NULL DEFAULT '',
                        goal                 TEXT NOT NULL DEFAULT '',
                        summary              TEXT NOT NULL DEFAULT '',
                        successful_strategy  TEXT NOT NULL DEFAULT '',
                        tool_sequence        TEXT NOT NULL DEFAULT '[]',
                        outcome              TEXT NOT NULL DEFAULT 'SUCCESS',
                        lessons_learned      TEXT NOT NULL DEFAULT '',
                        timestamp            REAL NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_episodic_type
                        ON episodic_memories(task_type);

                    CREATE TABLE IF NOT EXISTS semantic_knowledge (
                        record_id         TEXT PRIMARY KEY,
                        concept           TEXT NOT NULL DEFAULT '',
                        category          TEXT NOT NULL DEFAULT '',
                        content           TEXT NOT NULL DEFAULT '',
                        related_entities  TEXT NOT NULL DEFAULT '[]',
                        confidence        REAL NOT NULL DEFAULT 1.0,
                        source            TEXT NOT NULL DEFAULT 'USER_EXPLICIT',
                        timestamp         REAL NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_semantic_cat
                        ON semantic_knowledge(category);

                    CREATE TABLE IF NOT EXISTS user_preferences (
                        preference_id       TEXT PRIMARY KEY,
                        key                 TEXT UNIQUE NOT NULL,
                        category            TEXT NOT NULL DEFAULT '',
                        value               TEXT NOT NULL DEFAULT '',
                        applicable_tools    TEXT NOT NULL DEFAULT '[]',
                        applicable_intents  TEXT NOT NULL DEFAULT '[]',
                        timestamp           REAL NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_user_pref_cat
                        ON user_preferences(category);
                """)
                logger.info(f"[LayeredMemoryManager] Bootstrapped memory layers at {self.db_path}")

    # --------------------------------------------------------------------------
    # Layer Specifications & Ownership
    # --------------------------------------------------------------------------

    @staticmethod
    def get_layer_spec(layer: MemoryLayerType) -> MemoryLayerSpec:
        """Returns the formal operational specification for a memory layer."""
        return ALL_MEMORY_LAYER_SPECS[layer]

    # --------------------------------------------------------------------------
    # Layer 1: Conversation Session Memory
    # --------------------------------------------------------------------------

    def record_conversation_turn(
        self,
        session_id: str,
        conversation_id: str,
        role: str,
        content: str,
        active_topic: str = "General",
        user_mood: str = "neutral",
    ) -> None:
        """Records a dialogue turn in Conversation Session Memory."""
        now = time.time()
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute("SELECT turns FROM conversation_sessions WHERE session_id = ?", (session_id,))
                    row = cur.fetchone()
                    turns: List[Dict[str, str]] = []
                    if row:
                        try:
                            turns = json.loads(row["turns"] or "[]")
                        except Exception:
                            turns = []
                    turns.append({"role": role, "content": content})
                    if len(turns) > 20:  # Prune to retention limit
                        turns = turns[-20:]

                    conn.execute("""
                        INSERT INTO conversation_sessions (session_id, conversation_id, active_topic, user_mood, turns, last_active_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(session_id) DO UPDATE SET
                            conversation_id = excluded.conversation_id,
                            active_topic = excluded.active_topic,
                            user_mood = excluded.user_mood,
                            turns = excluded.turns,
                            last_active_at = excluded.last_active_at
                    """, (session_id, conversation_id, active_topic, user_mood, json.dumps(turns), now))
            except Exception as e:
                logger.error(f"[LayeredMemoryManager] Failed to record conversation turn: {e}")

    def get_conversation_session(self, session_id: str) -> Optional[ConversationSessionMemory]:
        """Loads Conversation Session Memory."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute("SELECT * FROM conversation_sessions WHERE session_id = ?", (session_id,))
                    row = cur.fetchone()
                    if not row:
                        return None
                    return ConversationSessionMemory(
                        session_id=row["session_id"],
                        conversation_id=row["conversation_id"],
                        turns=json.loads(row["turns"] or "[]"),
                        active_topic=row["active_topic"],
                        user_mood=row["user_mood"],
                        last_active_at=row["last_active_at"],
                    )
            except Exception as e:
                logger.error(f"[LayeredMemoryManager] Failed to get conversation session: {e}")
                return None

    # --------------------------------------------------------------------------
    # Layer 2: Task Working Memory (AUTHORITATIVE)
    # --------------------------------------------------------------------------

    def get_task_working_memory(self, task_id: str) -> Optional[TaskWorkingMemory]:
        """
        Loads authoritative Task Working Memory directly from TaskStateStore.
        Reflects current execution state, variables, checkpoints, and recovery attempts.
        """
        canonical_task = self._task_store.get_canonical_task(task_id)
        if not canonical_task:
            return None

        # Build TaskWorkingMemory from authoritative CanonicalTaskState
        return TaskWorkingMemory(
            task_id=canonical_task.task_id,
            goal=canonical_task.goal,
            variables=canonical_task.variables,
            milestones=[{"milestone": canonical_task.current_milestone}] if canonical_task.current_milestone else [],
            current_state=canonical_task.status,
            verified_actions=canonical_task.verified_artifacts,
            failures=[],
            recovery_attempts=[canonical_task.recovery_state] if canonical_task.recovery_state else [],
            pending_input=canonical_task.pending_user_input,
            checkpoints=canonical_task.checkpoints,
        )

    # --------------------------------------------------------------------------
    # Layer 3: Episodic Memory
    # --------------------------------------------------------------------------

    def store_episodic_memory(self, record: EpisodicMemoryRecord) -> bool:
        """Stores a completed execution episode in Episodic Memory."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    conn.execute("""
                        INSERT INTO episodic_memories (
                            episode_id, task_type, goal, summary, successful_strategy,
                            tool_sequence, outcome, lessons_learned, timestamp
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(episode_id) DO UPDATE SET
                            summary = excluded.summary,
                            successful_strategy = excluded.successful_strategy,
                            outcome = excluded.outcome,
                            lessons_learned = excluded.lessons_learned
                    """, (
                        record.episode_id,
                        record.task_type,
                        record.goal,
                        record.summary,
                        record.successful_strategy,
                        json.dumps(record.tool_sequence),
                        record.outcome,
                        record.lessons_learned,
                        record.timestamp,
                    ))
                return True
            except Exception as e:
                logger.error(f"[LayeredMemoryManager] Failed to store episodic memory: {e}")
                return False

    def search_episodic_memories(
        self,
        goal: str = "",
        task_type: str = "",
        limit: int = 2
    ) -> List[EpisodicMemoryRecord]:
        """Searches episodic memories matching task type or goal keywords."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute("SELECT * FROM episodic_memories ORDER BY timestamp DESC")
                    rows = cur.fetchall()
                    matches: List[Tuple[float, EpisodicMemoryRecord]] = []
                    goal_words = set(re.findall(r"\w+", goal.lower()))

                    for r in rows:
                        rec = EpisodicMemoryRecord(
                            episode_id=r["episode_id"],
                            task_type=r["task_type"],
                            goal=r["goal"],
                            summary=r["summary"],
                            successful_strategy=r["successful_strategy"],
                            tool_sequence=json.loads(r["tool_sequence"] or "[]"),
                            outcome=r["outcome"],
                            lessons_learned=r["lessons_learned"],
                            timestamp=r["timestamp"],
                        )
                        score = 0.0
                        if task_type and rec.task_type.lower() == task_type.lower():
                            score += 2.0
                        # Overlap with goal tokens
                        rec_words = set(re.findall(r"\w+", rec.goal.lower() + " " + rec.summary.lower()))
                        overlap = len(goal_words & rec_words)
                        if overlap > 0:
                            score += overlap * 0.5

                        if score > 0.5:
                            matches.append((score, rec))

                    matches.sort(key=lambda x: x[0], reverse=True)
                    return [m[1] for m in matches[:limit]]
            except Exception as e:
                logger.error(f"[LayeredMemoryManager] Error searching episodic memories: {e}")
                return []

    # --------------------------------------------------------------------------
    # Layer 4: Semantic Memory
    # --------------------------------------------------------------------------

    def store_semantic_memory(self, record: SemanticMemoryRecord) -> bool:
        """Stores reusable domain knowledge in Semantic Memory."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    conn.execute("""
                        INSERT INTO semantic_knowledge (
                            record_id, concept, category, content, related_entities, confidence, source, timestamp
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(record_id) DO UPDATE SET
                            concept = excluded.concept,
                            category = excluded.category,
                            content = excluded.content,
                            related_entities = excluded.related_entities,
                            confidence = excluded.confidence
                    """, (
                        record.record_id,
                        record.concept,
                        record.category,
                        record.content,
                        json.dumps(record.related_entities),
                        record.confidence,
                        record.source,
                        record.timestamp,
                    ))
                return True
            except Exception as e:
                logger.error(f"[LayeredMemoryManager] Failed to store semantic memory: {e}")
                return False

    def search_semantic_memories(
        self,
        query: str,
        category: Optional[str] = None,
        limit: int = 3
    ) -> List[SemanticMemoryRecord]:
        """Searches semantic facts strictly matching query entities/concepts."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute("SELECT * FROM semantic_knowledge")
                    rows = cur.fetchall()
                    matches: List[Tuple[float, SemanticMemoryRecord]] = []
                    q_words = set(re.findall(r"\w+", query.lower()))

                    for r in rows:
                        rec = SemanticMemoryRecord(
                            record_id=r["record_id"],
                            concept=r["concept"],
                            category=r["category"],
                            content=r["content"],
                            related_entities=json.loads(r["related_entities"] or "[]"),
                            confidence=r["confidence"],
                            source=r["source"],
                            timestamp=r["timestamp"],
                        )
                        if category and rec.category.lower() != category.lower():
                            continue

                        # Strict entity / concept matching: MUST match concept or related entities
                        matched = False
                        score = 0.0
                        if rec.concept.lower() in query.lower() or any(w in rec.concept.lower() for w in q_words if len(w) > 3):
                            matched = True
                            score += 2.0
                        for ent in rec.related_entities:
                            if ent.lower() in query.lower():
                                matched = True
                                score += 1.5

                        if matched:
                            matches.append((score, rec))

                    matches.sort(key=lambda x: x[0], reverse=True)
                    return [m[1] for m in matches[:limit]]
            except Exception as e:
                logger.error(f"[LayeredMemoryManager] Error searching semantic memories: {e}")
                return []

    # --------------------------------------------------------------------------
    # Layer 5: User Preference Memory
    # --------------------------------------------------------------------------

    def store_user_preference(self, record: UserPreferenceMemoryRecord) -> bool:
        """Stores explicit user preference in User Preference Memory."""
        with self._db_lock:
            try:
                with self._conn() as conn:
                    conn.execute("""
                        INSERT INTO user_preferences (
                            preference_id, key, category, value, applicable_tools, applicable_intents, timestamp
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(key) DO UPDATE SET
                            category = excluded.category,
                            value = excluded.value,
                            applicable_tools = excluded.applicable_tools,
                            applicable_intents = excluded.applicable_intents,
                            timestamp = excluded.timestamp
                    """, (
                        record.preference_id,
                        record.key,
                        record.category,
                        json.dumps(record.value, default=str),
                        json.dumps(record.applicable_tools),
                        json.dumps(record.applicable_intents),
                        record.timestamp,
                    ))
                return True
            except Exception as e:
                logger.error(f"[LayeredMemoryManager] Failed to store user preference: {e}")
                return False

    def search_user_preferences(
        self,
        current_app_or_tool: Optional[str] = None,
        current_intent: Optional[str] = None,
        limit: int = 5
    ) -> List[UserPreferenceMemoryRecord]:
        """
        Retrieves user preferences STRICTLY matching the current active tool, app, or intent.
        Excludes completely unrelated preferences (e.g., Spotify preferences during bus booking).
        """
        with self._db_lock:
            try:
                with self._conn() as conn:
                    cur = conn.execute("SELECT * FROM user_preferences")
                    rows = cur.fetchall()
                    matches: List[UserPreferenceMemoryRecord] = []

                    norm_tool = (current_app_or_tool or "").lower().strip()
                    norm_intent = (current_intent or "").lower().strip()

                    for r in rows:
                        tools = [t.lower() for t in json.loads(r["applicable_tools"] or "[]")]
                        intents = [i.lower() for i in json.loads(r["applicable_intents"] or "[]")]
                        category = (r["category"] or "").lower()

                        matched = False
                        # Match by tool or app
                        if norm_tool and (norm_tool in tools or norm_tool in category):
                            matched = True
                        # Match by intent
                        if norm_intent and (norm_intent in intents or norm_intent in category):
                            matched = True

                        if matched:
                            val_raw = r["value"]
                            try:
                                parsed_val = json.loads(val_raw)
                            except Exception:
                                parsed_val = val_raw
                            matches.append(UserPreferenceMemoryRecord(
                                preference_id=r["preference_id"],
                                key=r["key"],
                                category=r["category"],
                                value=parsed_val,
                                applicable_tools=tools,
                                applicable_intents=intents,
                                timestamp=r["timestamp"],
                            ))

                    return matches[:limit]
            except Exception as e:
                logger.error(f"[LayeredMemoryManager] Error searching user preferences: {e}")
                return []

    # --------------------------------------------------------------------------
    # Memory Retrieval Interface (Selective Context Assembly)
    # --------------------------------------------------------------------------

    def retrieve_relevant_memory(
        self,
        current_task: Optional[CanonicalTaskState] = None,
        current_goal: Optional[str] = None,
        current_state: Optional[str] = None,
        current_intent: Optional[str] = None,
        current_app_or_tool: Optional[str] = None,
        current_conversation: Optional[List[Dict[str, Any]]] = None,
        session_id: Optional[str] = None,
        max_total_chars: int = 4000,
    ) -> MemoryContextBundle:
        """
        Authoritative Selective Memory Retrieval Interface.

        Accepts:
        - current_task: CanonicalTaskState
        - current_goal: Goal string
        - current_state: Active execution state
        - current_intent: Intent string
        - current_app_or_tool: Active tool or target application
        - current_conversation: Recent turn history
        - max_total_chars: Maximum overall prompt budget cap

        Returns:
        - MemoryContextBundle with ONLY relevant memories from the 5 explicit layers.
        """
        # Resolve goal, state, intent from current_task if provided
        goal_text = current_goal or (current_task.goal if current_task else "")
        intent_text = current_intent or (current_task.intent if current_task else "")
        app_or_tool = current_app_or_tool or (current_task.active_tool if current_task else None)

        # 1. Authoritative Task Working Memory (Layer 2)
        task_mem: Optional[TaskWorkingMemory] = None
        if current_task:
            task_mem = self.get_task_working_memory(current_task.task_id)

        # 2. Conversation Session Memory (Layer 1)
        conv_mem: Optional[ConversationSessionMemory] = None
        if current_conversation is not None:
            conv_mem = ConversationSessionMemory(
                session_id=session_id or (current_task.session_id if current_task else "default_session"),
                turns=[{"role": t.get("role", "user"), "content": t.get("content", "")} for t in current_conversation]
            )
        elif session_id:
            conv_mem = self.get_conversation_session(session_id)

        # 3. Relevant Episodic Memories (Layer 3) - Selective search
        episodic_memories: List[EpisodicMemoryRecord] = []
        if goal_text or intent_text:
            episodic_memories = self.search_episodic_memories(
                goal=goal_text,
                task_type=intent_text,
                limit=2
            )

        # 4. Relevant Semantic Memories (Layer 4) - Selective search
        semantic_memories: List[SemanticMemoryRecord] = []
        if goal_text:
            semantic_memories = self.search_semantic_memories(
                query=goal_text,
                limit=3
            )

        # 5. Relevant User Preferences (Layer 5) - Strictly filtered by tool/intent
        user_preferences: List[UserPreferenceMemoryRecord] = []
        if app_or_tool or intent_text:
            user_preferences = self.search_user_preferences(
                current_app_or_tool=app_or_tool,
                current_intent=intent_text,
                limit=5
            )

        return MemoryContextBundle(
            task_working_memory=task_mem,
            conversation_memory=conv_mem,
            episodic_memories=episodic_memories,
            semantic_memories=semantic_memories,
            user_preferences=user_preferences,
            max_total_chars=max_total_chars,
        )


def get_layered_memory_manager(
    db_path: Optional[str] = None,
    task_store: Optional[TaskStateStore] = None,
) -> LayeredMemoryManager:
    """Returns singleton instance of LayeredMemoryManager."""
    return LayeredMemoryManager.get_instance(db_path, task_store)
