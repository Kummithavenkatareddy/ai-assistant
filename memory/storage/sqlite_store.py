"""
Authoritative SQLite Storage for Sam Persistent Memory (R3).

Core Invariant:
SQLite is the SOLE SOURCE OF TRUTH for all persistent memory records.
Vector index is a rebuildable projection of SQLite records.
"""

from __future__ import annotations

import os
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import List, Dict, Any, Optional

from logs.logger import logger
from memory.models import MemoryItem, MemoryType, MemoryStatus, SensitivityLevel


class AuthoritativeMemoryStore:
    """Thread-safe SQLite store for structured persistent memories."""

    _instance: Optional["AuthoritativeMemoryStore"] = None
    _lock = threading.Lock()

    def __init__(self, db_path: Optional[str] = None) -> None:
        from persistence.database import resolve_memory_database_path, ensure_parent_dir
        self.db_path = resolve_memory_database_path(db_path)
        ensure_parent_dir(self.db_path)
        self._db_lock = threading.RLock()
        self._bootstrap()

    @classmethod
    def get_instance(cls, db_path: Optional[str] = None) -> "AuthoritativeMemoryStore":
        from persistence.database import resolve_memory_database_path
        target_path = resolve_memory_database_path(db_path)
        with cls._lock:
            if cls._instance is None or (db_path is None and cls._instance.db_path != target_path):
                cls._instance = cls(target_path)
            return cls._instance

    @classmethod
    def reset_instance(cls, target_db_path: Optional[str] = None) -> None:
        """Resets singleton for test isolation (optionally scoped to target_db_path)."""
        with cls._lock:
            if cls._instance is not None and target_db_path is not None:
                cur_path = getattr(cls._instance, "db_path", None)
                if cur_path and os.path.abspath(str(cur_path)) != os.path.abspath(str(target_db_path)):
                    return
            cls._instance = None

    @contextmanager
    def _conn(self):
        from persistence.database import open_sqlite_connection
        conn, should_close = open_sqlite_connection(
            self.db_path,
            timeout=30.0,
            foreign_keys=False,
            wal_mode=True,
            owner_key=f"authoritative_memory:{self.db_path}",
        )
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            if should_close:
                conn.close()

    def _bootstrap(self) -> None:
        """Bootstraps authoritative persistent memory tables via canonical migrations."""
        from persistence.migrations import ensure_authoritative_memory_schema

        with self._db_lock:
            with self._conn() as conn:
                ensure_authoritative_memory_schema(conn, lock=self._db_lock)
                logger.info(f"[MemoryStore] Authoritative DB ready at {self.db_path}")

    def _insert_with_conn(self, conn, item: MemoryItem) -> None:
        conn.execute("""
            INSERT INTO persistent_memories (
                memory_id, memory_type, key, value, content, entity_id, user_id,
                source, confidence, importance, created_at, updated_at, last_accessed_at,
                access_count, status, version, embedding_version, sensitivity,
                superseded_by, metadata
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            item.memory_id,
            item.memory_type.value,
            item.key,
            item.value,
            item.content,
            item.entity_id,
            item.user_id,
            item.source,
            item.confidence,
            item.importance,
            item.created_at,
            item.updated_at,
            item.last_accessed_at,
            item.access_count,
            item.status.value,
            item.version,
            item.embedding_version,
            item.sensitivity.value,
            item.superseded_by,
            json.dumps(item.metadata),
        ))

    def insert(self, item: MemoryItem) -> MemoryItem:
        """Inserts a new memory item into SQLite."""
        with self._db_lock:
            with self._conn() as conn:
                self._insert_with_conn(conn, item)
            logger.info(f"[MemoryStore] Inserted memory_id={item.memory_id} type={item.memory_type.value} key={item.key!r}")
            return item

    def insert_batch(self, items: List[MemoryItem]) -> List[MemoryItem]:
        """Inserts multiple memory items in a single ACID transaction."""
        if not items:
            return []
        rows = [
            (
                it.memory_id,
                it.memory_type.value,
                it.key,
                it.value,
                it.content,
                it.entity_id,
                it.user_id,
                it.source,
                it.confidence,
                it.importance,
                it.created_at,
                it.updated_at,
                it.last_accessed_at,
                it.access_count,
                it.status.value,
                it.version,
                it.embedding_version,
                it.sensitivity.value,
                it.superseded_by,
                json.dumps(it.metadata),
            )
            for it in items
        ]
        with self._db_lock:
            with self._conn() as conn:
                conn.executemany("""
                    INSERT INTO persistent_memories (
                        memory_id, memory_type, key, value, content, entity_id, user_id,
                        source, confidence, importance, created_at, updated_at, last_accessed_at,
                        access_count, status, version, embedding_version, sensitivity,
                        superseded_by, metadata
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, rows)
            logger.info(f"[MemoryStore] Inserted batch of {len(items)} memory records")
            return items

    def get(self, memory_id: str) -> Optional[MemoryItem]:
        """Retrieves a memory item by ID."""
        with self._db_lock:
            with self._conn() as conn:
                cur = conn.execute("SELECT * FROM persistent_memories WHERE memory_id = ?", (memory_id,))
                row = cur.fetchone()
                if row:
                    return MemoryItem.from_dict(dict(row))
        return None

    def get_by_key(self, key: str, memory_type: Optional[MemoryType] = None, user_id: str = "default_user") -> Optional[MemoryItem]:
        """Retrieves active memory item by key."""
        if not key:
            return None
        with self._db_lock:
            with self._conn() as conn:
                if memory_type:
                    cur = conn.execute(
                        "SELECT * FROM persistent_memories WHERE key = ? AND memory_type = ? AND user_id = ? AND status = 'ACTIVE' ORDER BY updated_at DESC LIMIT 1",
                        (key, memory_type.value, user_id)
                    )
                else:
                    cur = conn.execute(
                        "SELECT * FROM persistent_memories WHERE key = ? AND user_id = ? AND status = 'ACTIVE' ORDER BY updated_at DESC LIMIT 1",
                        (key, user_id)
                    )
                row = cur.fetchone()
                if row:
                    return MemoryItem.from_dict(dict(row))
        return None

    def update(self, item: MemoryItem) -> MemoryItem:
        """Updates an existing memory item."""
        item.updated_at = time.time()
        item.version += 1
        with self._db_lock:
            with self._conn() as conn:
                conn.execute("""
                    UPDATE persistent_memories SET
                        memory_type = ?,
                        key = ?,
                        value = ?,
                        content = ?,
                        entity_id = ?,
                        user_id = ?,
                        source = ?,
                        confidence = ?,
                        importance = ?,
                        updated_at = ?,
                        last_accessed_at = ?,
                        access_count = ?,
                        status = ?,
                        version = ?,
                        embedding_version = ?,
                        sensitivity = ?,
                        superseded_by = ?,
                        metadata = ?
                    WHERE memory_id = ?
                """, (
                    item.memory_type.value,
                    item.key,
                    item.value,
                    item.content,
                    item.entity_id,
                    item.user_id,
                    item.source,
                    item.confidence,
                    item.importance,
                    item.updated_at,
                    item.last_accessed_at,
                    item.access_count,
                    item.status.value,
                    item.version,
                    item.embedding_version,
                    item.sensitivity.value,
                    item.superseded_by,
                    json.dumps(item.metadata),
                    item.memory_id,
                ))
            logger.info(f"[MemoryStore] Updated memory_id={item.memory_id} (version={item.version})")
            return item

    def mark_superseded(self, old_memory_id: str, new_memory_id: str) -> bool:
        """Marks an existing memory as superseded by a newer contradictory memory."""
        with self._db_lock:
            with self._conn() as conn:
                conn.execute("""
                    UPDATE persistent_memories SET
                        status = 'SUPERSEDED',
                        superseded_by = ?,
                        updated_at = ?
                    WHERE memory_id = ?
                """, (new_memory_id, time.time(), old_memory_id))
            logger.info(f"[MemoryStore] Marked memory_id={old_memory_id} SUPERSEDED by {new_memory_id}")
            return True

    def replace_superseded_atomic(self, old_memory_id: str, new_item: MemoryItem) -> MemoryItem:
        """Atomically supersedes an active memory record and inserts its replacement in one SQLite transaction."""
        now = time.time()
        with self._db_lock:
            with self._conn() as conn:
                cur = conn.execute(
                    "SELECT memory_id, key, user_id, status FROM persistent_memories WHERE memory_id = ?",
                    (old_memory_id,),
                )
                row = cur.fetchone()
                if not row:
                    raise ValueError(f"Expected active memory '{old_memory_id}' not found")
                if str(row["status"]) != MemoryStatus.ACTIVE.value:
                    raise ValueError(f"Expected memory '{old_memory_id}' is not ACTIVE (status={row['status']})")
                if str(row["user_id"]) != new_item.user_id or str(row["key"]) != new_item.key:
                    raise ValueError(
                        f"Cross-category or cross-user supersession blocked: "
                        f"old=({row['user_id']}, {row['key']!r}) != new=({new_item.user_id}, {new_item.key!r})"
                    )
                upd = conn.execute(
                    """
                    UPDATE persistent_memories SET
                        status = 'SUPERSEDED',
                        superseded_by = ?,
                        updated_at = ?
                    WHERE memory_id = ? AND status = 'ACTIVE'
                    """,
                    (new_item.memory_id, now, old_memory_id),
                )
                if upd.rowcount != 1:
                    raise RuntimeError(f"Failed atomic supersede transition for '{old_memory_id}'")
                self._insert_with_conn(conn, new_item)
            logger.info(
                f"[MemoryStore] Atomically superseded memory_id={old_memory_id} "
                f"with {new_item.memory_id} key={new_item.key!r}"
            )
            return new_item

    def delete(self, memory_id: str, hard: bool = False) -> bool:
        """Deletes a memory item (soft-delete by default, recording tombstone)."""
        now = time.time()
        with self._db_lock:
            with self._conn() as conn:
                if hard:
                    conn.execute("DELETE FROM persistent_memories WHERE memory_id = ?", (memory_id,))
                else:
                    conn.execute("""
                        UPDATE persistent_memories SET
                            status = 'DELETED',
                            updated_at = ?
                        WHERE memory_id = ?
                    """, (now, memory_id))
                conn.execute("INSERT OR REPLACE INTO memory_tombstones (memory_id, deleted_at) VALUES (?, ?)", (memory_id, now))
            logger.info(f"[MemoryStore] Deleted memory_id={memory_id} (hard={hard})")
            return True

    def list_active(
        self,
        memory_type: Optional[MemoryType] = None,
        user_id: Optional[str] = None,
        limit: int = 100,
        offset: int = 0
    ) -> List[MemoryItem]:
        """Lists active memory items with optional type and user filtering."""
        with self._db_lock:
            with self._conn() as conn:
                query = "SELECT * FROM persistent_memories WHERE status = 'ACTIVE'"
                params: List[Any] = []
                if memory_type:
                    query += " AND memory_type = ?"
                    params.append(memory_type.value)
                if user_id:
                    query += " AND user_id = ?"
                    params.append(user_id)
                query += " ORDER BY updated_at DESC LIMIT ? OFFSET ?"
                params.extend([limit, offset])

                cur = conn.execute(query, params)
                return [MemoryItem.from_dict(dict(r)) for r in cur.fetchall()]

    def list_all_for_rebuild(self) -> List[MemoryItem]:
        """Retrieves all non-deleted memories for vector index rebuilding."""
        with self._db_lock:
            with self._conn() as conn:
                cur = conn.execute("SELECT * FROM persistent_memories WHERE status != 'DELETED'")
                return [MemoryItem.from_dict(dict(r)) for r in cur.fetchall()]

    def count(self, status: Optional[MemoryStatus] = None) -> int:
        """Returns count of persistent memories."""
        with self._db_lock:
            with self._conn() as conn:
                if status:
                    cur = conn.execute("SELECT COUNT(*) FROM persistent_memories WHERE status = ?", (status.value,))
                else:
                    cur = conn.execute("SELECT COUNT(*) FROM persistent_memories WHERE status != 'DELETED'")
                return cur.fetchone()[0]

    def search_structured(
        self,
        query: str,
        memory_type: Optional[MemoryType] = None,
        user_id: str = "default_user",
        limit: int = 10
    ) -> List[MemoryItem]:
        """Performs exact and keyword-matching structured search."""
        clean = (query or "").strip().lower()
        if not clean:
            return []

        pattern = f"%{clean}%"
        with self._db_lock:
            with self._conn() as conn:
                q = """
                    SELECT * FROM persistent_memories
                    WHERE status = 'ACTIVE' AND user_id = ?
                    AND (key LIKE ? OR value LIKE ? OR content LIKE ?)
                """
                params = [user_id, pattern, pattern, pattern]
                if memory_type:
                    q += " AND memory_type = ?"
                    params.append(memory_type.value)
                q += " ORDER BY importance DESC, updated_at DESC LIMIT ?"
                params.append(limit)

                cur = conn.execute(q, params)
                return [MemoryItem.from_dict(dict(r)) for r in cur.fetchall()]


def get_memory_store() -> AuthoritativeMemoryStore:
    return AuthoritativeMemoryStore.get_instance()
