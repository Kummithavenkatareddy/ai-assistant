"""Canonical database & vector storage path resolution for SAM.

Establishes a single authoritative path resolution policy across TaskStateStore,
ApprovalManager, MemoryManager, AuthoritativeMemoryStore, LayeredMemoryManager,
MemoryVectorStore, and ContactDB with fail-closed test isolation when TESTING=1.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import unquote, urlsplit


class UnsafeDatabasePathError(RuntimeError):
    """Raised when a test or isolated runtime attempts to fall back to production storage."""


_REPO_ROOT = os.path.normpath(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_PROD_DB_DIR = os.path.normpath(os.path.join(_REPO_ROOT, "database"))

_MEM_CONNS: Dict[str, sqlite3.Connection] = {}
_MEM_CONN_LOCKS: Dict[str, threading.RLock] = {}
_MEM_LOCK = threading.Lock()


def get_repo_root() -> str:
    """Returns normalized repository root path."""
    return _REPO_ROOT


def get_production_database_dir() -> str:
    """Returns normalized production database directory (<repo_root>/database)."""
    return _PROD_DB_DIR


def is_testing_mode() -> bool:
    """Returns True when running under explicit TESTING=1 or active pytest execution."""
    return (
        os.environ.get("TESTING", "").strip() == "1"
        or bool(os.environ.get("PYTEST_CURRENT_TEST", "").strip())
    )


def normalize_db_path(path: str) -> str:
    """Normalizes filesystem SQLite paths cleanly on Windows while preserving URIs and :memory:."""
    raw = str(path).strip()
    if raw == ":memory:" or raw.startswith("file:"):
        return raw
    return os.path.normpath(os.path.abspath(raw))


def _is_under_production_db_dir(path: str) -> bool:
    if path == ":memory:":
        return False
    if path.startswith("file:"):
        parsed = urlsplit(path)
        query_lower = (parsed.query or "").lower()
        if "mode=memory" in query_lower or parsed.path in (":memory:", "/:memory:"):
            return False
        raw_uri_path = unquote(parsed.path or "")
        if os.name == "nt" and raw_uri_path.startswith("/") and len(raw_uri_path) > 2 and raw_uri_path[2] == ":":
            raw_uri_path = raw_uri_path[1:]
        if not raw_uri_path:
            return False
        path = os.path.normpath(os.path.abspath(raw_uri_path))
    norm_target = os.path.normcase(normalize_db_path(path))
    norm_prod_dir = os.path.normcase(normalize_db_path(_PROD_DB_DIR))
    try:
        common = os.path.commonpath([norm_target, norm_prod_dir])
        return common == norm_prod_dir
    except ValueError:
        # Different drive letters on Windows
        return False


def assert_safe_database_path(path: str, *, logical_name: str = "database") -> str:
    """Fails closed if TESTING=1 mode resolves inside the repository production database directory."""
    normalized = normalize_db_path(path)
    if is_testing_mode() and _is_under_production_db_dir(normalized):
        raise UnsafeDatabasePathError(
            f"Refusing to open production {logical_name} path '{normalized}' while TESTING=1. "
            f"Configure an isolated SAM_DATABASE_PATH / SAM_DATA_DIR / store-specific env var or pass an isolated path."
        )
    return normalized


def resolve_task_database_path(explicit_path: Optional[str] = None) -> str:
    """Resolves the shared TaskStateStore & ApprovalManager SQLite path.

    Precedence:
    1. Explicit constructor `explicit_path`
    2. `SAM_DATABASE_PATH`
    3. `<SAM_DATA_DIR>/database/memory.db`
    4. Fail-closed under TESTING=1; otherwise `<repo_root>/database/memory.db`
    """
    if explicit_path is not None and str(explicit_path).strip():
        return assert_safe_database_path(explicit_path, logical_name="task/approval")

    env_db = os.environ.get("SAM_DATABASE_PATH", "").strip()
    if env_db:
        return assert_safe_database_path(env_db, logical_name="task/approval")

    env_data_dir = os.environ.get("SAM_DATA_DIR", "").strip()
    if env_data_dir:
        candidate = os.path.join(env_data_dir, "database", "memory.db")
        return assert_safe_database_path(candidate, logical_name="task/approval")

    if is_testing_mode():
        raise UnsafeDatabasePathError(
            "Unsafe database configuration under TESTING=1: no isolated task/approval database path "
            "provided. Set SAM_DATABASE_PATH or SAM_DATA_DIR, or pass explicit db_path."
        )
    return os.path.join(_PROD_DB_DIR, "memory.db")


def resolve_memory_database_path(explicit_path: Optional[str] = None) -> str:
    """Resolves persistent memory SQLite path cleanly preserving memory overrides.

    Precedence:
    1. Explicit constructor `explicit_path`
    2. `SAM_MEMORY_DATABASE_PATH`
    3. `SAM_DATABASE_PATH`
    4. `<SAM_DATA_DIR>/database/memory.db`
    5. Fail-closed under TESTING=1; otherwise `<repo_root>/database/memory.db`
    """
    if explicit_path is not None and str(explicit_path).strip():
        return assert_safe_database_path(explicit_path, logical_name="memory")

    env_mem = os.environ.get("SAM_MEMORY_DATABASE_PATH", "").strip()
    if env_mem:
        return assert_safe_database_path(env_mem, logical_name="memory")

    env_db = os.environ.get("SAM_DATABASE_PATH", "").strip()
    if env_db:
        return assert_safe_database_path(env_db, logical_name="memory")

    env_data_dir = os.environ.get("SAM_DATA_DIR", "").strip()
    if env_data_dir:
        return assert_safe_database_path(os.path.join(env_data_dir, "database", "memory.db"), logical_name="memory")

    if is_testing_mode():
        raise UnsafeDatabasePathError(
            "Unsafe memory database configuration under TESTING=1: set SAM_MEMORY_DATABASE_PATH, "
            "SAM_DATABASE_PATH, or SAM_DATA_DIR, or pass explicit db_path."
        )
    return os.path.join(_PROD_DB_DIR, "memory.db")


def resolve_contacts_database_path(explicit_path: Optional[str] = None) -> str:
    """Resolves WhatsApp ContactDB SQLite path, keeping distinct logical identity from memory/task DBs.

    Precedence:
    1. Explicit constructor `explicit_path`
    2. `SAM_CONTACTS_DATABASE_PATH`
    3. `<SAM_DATA_DIR>/database/contacts.db`
    4. Sibling `contacts.db` in directory of `SAM_DATABASE_PATH` (preserves separate DB identity)
    5. Fail-closed under TESTING=1; otherwise `<repo_root>/database/contacts.db`
    """
    if explicit_path is not None and str(explicit_path).strip():
        return assert_safe_database_path(explicit_path, logical_name="contacts")

    env_contacts = os.environ.get("SAM_CONTACTS_DATABASE_PATH", "").strip()
    if env_contacts:
        return assert_safe_database_path(env_contacts, logical_name="contacts")

    env_data_dir = os.environ.get("SAM_DATA_DIR", "").strip()
    if env_data_dir:
        return assert_safe_database_path(os.path.join(env_data_dir, "database", "contacts.db"), logical_name="contacts")

    env_db = os.environ.get("SAM_DATABASE_PATH", "").strip()
    if env_db:
        norm_db = normalize_db_path(env_db)
        if norm_db == ":memory:":
            return ":memory:"
        parent = os.path.dirname(norm_db)
        return assert_safe_database_path(os.path.join(parent, "contacts.db"), logical_name="contacts")

    if is_testing_mode():
        raise UnsafeDatabasePathError(
            "Unsafe contacts database configuration under TESTING=1: set SAM_CONTACTS_DATABASE_PATH, "
            "SAM_DATA_DIR, or SAM_DATABASE_PATH, or pass explicit db_path."
        )
    return os.path.join(_PROD_DB_DIR, "contacts.db")


def resolve_vector_store_directory(
    explicit_dir: Optional[str] = None,
    db_path: Optional[str] = None,
) -> str:
    """Resolves ChromaDB vector storage directory under the active isolated data root.

    Precedence:
    1. `explicit_dir`
    2. `db_path` (direct dir or `<dirname(db_path)>/chroma`)
    3. `SAM_VECTOR_DIR`
    4. `<SAM_DATA_DIR>/database/chroma`
    5. `<dirname(SAM_MEMORY_DATABASE_PATH or SAM_DATABASE_PATH)>/chroma`
    6. Fail-closed under TESTING=1; otherwise `<repo_root>/database/chroma`
    """
    if explicit_dir is not None and str(explicit_dir).strip():
        return assert_safe_database_path(explicit_dir, logical_name="vector_store")

    if db_path is not None and str(db_path).strip():
        norm_db = normalize_db_path(db_path)
        if os.path.isdir(norm_db):
            return assert_safe_database_path(norm_db, logical_name="vector_store")
        return assert_safe_database_path(os.path.join(os.path.dirname(norm_db), "chroma"), logical_name="vector_store")

    env_vec = os.environ.get("SAM_VECTOR_DIR", "").strip()
    if env_vec:
        return assert_safe_database_path(env_vec, logical_name="vector_store")

    env_data_dir = os.environ.get("SAM_DATA_DIR", "").strip()
    if env_data_dir:
        return assert_safe_database_path(os.path.join(env_data_dir, "database", "chroma"), logical_name="vector_store")

    env_mem_or_db = os.environ.get("SAM_MEMORY_DATABASE_PATH", "").strip() or os.environ.get("SAM_DATABASE_PATH", "").strip()
    if env_mem_or_db:
        norm_db = normalize_db_path(env_mem_or_db)
        if norm_db != ":memory:":
            return assert_safe_database_path(os.path.join(os.path.dirname(norm_db), "chroma"), logical_name="vector_store")

    if is_testing_mode():
        raise UnsafeDatabasePathError(
            "Unsafe vector store configuration under TESTING=1: set SAM_VECTOR_DIR, SAM_DATA_DIR, "
            "or SAM_DATABASE_PATH, or pass persist_directory."
        )
    return os.path.join(_PROD_DB_DIR, "chroma")


def ensure_parent_dir(path: str) -> None:
    """Creates parent directory cleanly for file-backed SQLite databases."""
    if path == ":memory:" or path.startswith("file:"):
        return
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)


def get_sqlite_lock(db_path: str, owner_key: Optional[str] = None) -> threading.RLock:
    """Returns a re-entrant lock bound to the logical shared SQLite connection key."""
    key = (owner_key or "default") if db_path == ":memory:" else normalize_db_path(db_path)
    with _MEM_LOCK:
        lock = _MEM_CONN_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _MEM_CONN_LOCKS[key] = lock
        return lock


def reset_in_memory_connections(
    owner_key: Optional[str] = None,
    owner_prefix: Optional[str] = None,
) -> int:
    """Closes and evicts cached ':memory:' SQLite connections so tests never leak state across resets."""
    closed = 0
    with _MEM_LOCK:
        if owner_key is not None:
            targets = [owner_key] if owner_key in _MEM_CONNS else []
        elif owner_prefix is not None:
            targets = [k for k in list(_MEM_CONNS.keys()) if k.startswith(owner_prefix)]
        else:
            targets = list(_MEM_CONNS.keys())

        for key in targets:
            conn = _MEM_CONNS.pop(key, None)
            _MEM_CONN_LOCKS.pop(key, None)
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
                closed += 1
    return closed


def close_connections_for_path(db_path: str) -> int:
    """Closes any managed cached connections bound to ``db_path`` (file path or ':memory:')."""
    norm = normalize_db_path(db_path)
    closed = 0
    with _MEM_LOCK:
        for key in list(_MEM_CONNS.keys()):
            if key == norm or key.endswith(f":{norm}") or key == db_path:
                conn = _MEM_CONNS.pop(key, None)
                _MEM_CONN_LOCKS.pop(key, None)
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    closed += 1
        _MEM_CONN_LOCKS.pop(norm, None)
    return closed


def open_sqlite_connection(
    db_path: str,
    *,
    timeout: float = 30.0,
    foreign_keys: bool = False,
    wal_mode: bool = True,
    owner_key: Optional[str] = None,
) -> tuple[sqlite3.Connection, bool]:
    """Opens a configured SQLite connection, preserving lifetime for ':memory:' databases.

    Returns (connection, should_close_on_exit). For ':memory:' connections, caches one
    shared connection per `owner_key` so bootstrapped tables persist across operations.
    """
    if db_path == ":memory:":
        key = owner_key or "default"
        with _MEM_LOCK:
            conn = _MEM_CONNS.get(key)
            if conn is None:
                conn = sqlite3.connect(":memory:", check_same_thread=False, timeout=timeout)
                conn.row_factory = sqlite3.Row
                if foreign_keys:
                    conn.execute("PRAGMA foreign_keys = ON")
                _MEM_CONNS[key] = conn
            if key not in _MEM_CONN_LOCKS:
                _MEM_CONN_LOCKS[key] = threading.RLock()
            return conn, False

    assert_safe_database_path(db_path, logical_name=owner_key or "sqlite")
    is_uri = str(db_path).startswith("file:")
    conn = sqlite3.connect(db_path, timeout=timeout, uri=is_uri)
    conn.row_factory = sqlite3.Row
    if foreign_keys:
        conn.execute("PRAGMA foreign_keys = ON")
    if wal_mode and "mode=memory" not in str(db_path).lower():
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn, True
