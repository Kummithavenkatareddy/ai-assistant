"""Canonical SQLite schema migrations for SAM persistence."""

from persistence.migrations.runner import (
    MigrationSpec,
    SchemaMigrationError,
    get_applied_migrations,
    get_table_columns,
    run_migrations,
)
from persistence.migrations.v001_task_approval_schema import (
    TASK_APPROVAL_MIGRATIONS,
    ensure_task_approval_schema,
)
from persistence.migrations.v002_contacts_schema import (
    CONTACTS_MIGRATIONS,
    ensure_contacts_schema,
)
from persistence.migrations.v003_memory_schema import (
    AUTHORITATIVE_MEMORY_MIGRATIONS,
    LAYERED_MEMORY_MIGRATIONS,
    MEMORY_MANAGER_MIGRATIONS,
    ensure_authoritative_memory_schema,
    ensure_layered_memory_schema,
    ensure_memory_manager_schema,
)

__all__ = [
    "AUTHORITATIVE_MEMORY_MIGRATIONS",
    "CONTACTS_MIGRATIONS",
    "LAYERED_MEMORY_MIGRATIONS",
    "MEMORY_MANAGER_MIGRATIONS",
    "MigrationSpec",
    "SchemaMigrationError",
    "TASK_APPROVAL_MIGRATIONS",
    "ensure_authoritative_memory_schema",
    "ensure_contacts_schema",
    "ensure_layered_memory_schema",
    "ensure_memory_manager_schema",
    "ensure_task_approval_schema",
    "get_applied_migrations",
    "get_table_columns",
    "run_migrations",
]
