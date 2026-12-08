"""Canonical persistence package for SAM storage path resolution and database adapters."""

from persistence.database import (
    UnsafeDatabasePathError,
    assert_safe_database_path,
    close_connections_for_path,
    ensure_parent_dir,
    get_production_database_dir,
    get_repo_root,
    get_sqlite_lock,
    is_testing_mode,
    normalize_db_path,
    open_sqlite_connection,
    reset_in_memory_connections,
    resolve_contacts_database_path,
    resolve_memory_database_path,
    resolve_task_database_path,
    resolve_vector_store_directory,
)

__all__ = [
    "UnsafeDatabasePathError",
    "assert_safe_database_path",
    "close_connections_for_path",
    "ensure_parent_dir",
    "get_production_database_dir",
    "get_repo_root",
    "get_sqlite_lock",
    "is_testing_mode",
    "normalize_db_path",
    "open_sqlite_connection",
    "reset_in_memory_connections",
    "resolve_contacts_database_path",
    "resolve_memory_database_path",
    "resolve_task_database_path",
    "resolve_vector_store_directory",
]
