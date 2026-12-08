"""Canonical versioned SQLite schema migrations for TaskStateStore and ApprovalManager."""

from __future__ import annotations

import sqlite3
import threading
from typing import List, Optional

from persistence.migrations.runner import MigrationSpec, get_table_columns, run_migrations

_BASE_TABLE_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS tasks (
        task_id      TEXT PRIMARY KEY,
        workflow_id  TEXT NOT NULL DEFAULT '',
        action       TEXT NOT NULL DEFAULT '',
        status       TEXT NOT NULL DEFAULT 'RUNNING',
        created_at   REAL NOT NULL,
        updated_at   REAL NOT NULL,
        terminal_at  REAL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS canonical_tasks (
        task_id              TEXT PRIMARY KEY,
        session_id           TEXT NOT NULL DEFAULT '',
        conversation_id      TEXT NOT NULL DEFAULT '',
        parent_task_id       TEXT,
        goal                 TEXT NOT NULL DEFAULT '',
        intent               TEXT NOT NULL DEFAULT '',
        status               TEXT NOT NULL DEFAULT 'CREATED',
        priority             TEXT NOT NULL DEFAULT 'NORMAL',
        current_milestone    TEXT,
        current_state        TEXT NOT NULL DEFAULT 'CREATED',
        variables            TEXT NOT NULL DEFAULT '{}',
        constraints          TEXT NOT NULL DEFAULT '[]',
        required_resources   TEXT NOT NULL DEFAULT '[]',
        active_agent         TEXT,
        active_tool          TEXT,
        pending_question     TEXT,
        pending_user_input   TEXT,
        pending_input_schema TEXT NOT NULL DEFAULT '{}',
        waiting_reason       TEXT,
        waiting_since        REAL,
        resumable            INTEGER NOT NULL DEFAULT 1,
        checkpoints          TEXT NOT NULL DEFAULT '[]',
        verified_artifacts   TEXT NOT NULL DEFAULT '[]',
        recovery_state       TEXT NOT NULL DEFAULT '{}',
        retry_count          INTEGER NOT NULL DEFAULT 0,
        task_deadline        REAL,
        context_version      INTEGER NOT NULL DEFAULT 1,
        task_version         INTEGER NOT NULL DEFAULT 1,
        created_at           REAL NOT NULL,
        updated_at           REAL NOT NULL,
        completed_at         REAL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS task_executions (
        execution_id    TEXT PRIMARY KEY,
        task_id         TEXT NOT NULL,
        execution_owner TEXT NOT NULL DEFAULT 'FOREGROUND',
        status          TEXT NOT NULL DEFAULT 'RUNNING',
        started_at      REAL NOT NULL,
        finished_at     REAL,
        FOREIGN KEY(task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS task_events (
        event_id     INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id      TEXT NOT NULL,
        execution_id TEXT NOT NULL DEFAULT '',
        event_type   TEXT NOT NULL,
        timestamp    REAL NOT NULL,
        payload      TEXT NOT NULL DEFAULT '{}'
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pending_workflows (
        workflow_id   TEXT PRIMARY KEY,
        task_id       TEXT NOT NULL,
        expected_slot TEXT NOT NULL DEFAULT '',
        state         TEXT NOT NULL DEFAULT 'WAITING_FOR_USER',
        updated_at    REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS browser_task_contexts (
        task_id                  TEXT PRIMARY KEY,
        goal_id                  TEXT NOT NULL DEFAULT '',
        browser_session_id       TEXT NOT NULL DEFAULT '',
        profile_id               TEXT NOT NULL DEFAULT '',
        context_id               TEXT NOT NULL DEFAULT '',
        task_tab_id              TEXT NOT NULL DEFAULT '',
        page_id                  TEXT NOT NULL DEFAULT '',
        goal                     TEXT NOT NULL DEFAULT '',
        status                   TEXT NOT NULL DEFAULT 'CREATED',
        current_milestone        TEXT NOT NULL DEFAULT '',
        completed_milestones     TEXT NOT NULL DEFAULT '[]',
        pending_milestones       TEXT NOT NULL DEFAULT '[]',
        variables                TEXT NOT NULL DEFAULT '{}',
        constraints              TEXT NOT NULL DEFAULT '{}',
        decisions                TEXT NOT NULL DEFAULT '[]',
        recent_actions           TEXT NOT NULL DEFAULT '[]',
        last_observation_summary TEXT NOT NULL DEFAULT '',
        last_verified_state      TEXT NOT NULL DEFAULT '{}',
        checkpoints              TEXT NOT NULL DEFAULT '[]',
        pending_user_action      TEXT NOT NULL DEFAULT '{}',
        recovery_state           TEXT NOT NULL DEFAULT '{}',
        current_url              TEXT NOT NULL DEFAULT '',
        current_page_identity    TEXT NOT NULL DEFAULT '',
        active_tab_id            TEXT NOT NULL DEFAULT '',
        timestamps               TEXT NOT NULL DEFAULT '{}',
        page_interaction_mode    TEXT NOT NULL DEFAULT 'AGENT_CONTROLLED',
        destination_verification TEXT NOT NULL DEFAULT '{}',
        platform_discovery       TEXT NOT NULL DEFAULT '{}',
        observation_fingerprint  TEXT NOT NULL DEFAULT '',
        created_at               REAL NOT NULL,
        updated_at               REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS browser_task_checkpoints (
        checkpoint_id       INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id             TEXT NOT NULL,
        milestone           TEXT NOT NULL DEFAULT '',
        state               TEXT NOT NULL DEFAULT '',
        variables           TEXT NOT NULL DEFAULT '{}',
        current_url         TEXT NOT NULL DEFAULT '',
        page_identity       TEXT NOT NULL DEFAULT '',
        decision            TEXT NOT NULL DEFAULT '{}',
        verification_result TEXT NOT NULL DEFAULT '{}',
        timestamp           REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS browser_task_events (
        event_id     INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id      TEXT NOT NULL,
        milestone    TEXT NOT NULL DEFAULT '',
        action       TEXT NOT NULL DEFAULT '',
        target       TEXT NOT NULL DEFAULT '',
        result       TEXT NOT NULL DEFAULT '',
        verification TEXT NOT NULL DEFAULT '{}',
        timestamp    REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS trusted_approvals (
        approval_id             TEXT PRIMARY KEY,
        task_id                 TEXT NOT NULL,
        parent_task_id          TEXT NOT NULL DEFAULT '',
        step_id                 TEXT NOT NULL DEFAULT '',
        plan_id                 TEXT NOT NULL DEFAULT '',
        plan_version            TEXT NOT NULL DEFAULT '',
        attempt_id              TEXT NOT NULL DEFAULT '',
        request_id              TEXT NOT NULL DEFAULT '',
        confirmation_id         TEXT NOT NULL DEFAULT '',
        session_id              TEXT NOT NULL,
        turn_id                 TEXT NOT NULL DEFAULT '',
        agent_identity          TEXT NOT NULL,
        tool_name               TEXT NOT NULL,
        operation               TEXT NOT NULL DEFAULT '',
        resource_type           TEXT NOT NULL DEFAULT '',
        canonical_resource_id   TEXT NOT NULL,
        canonical_arg_digest    TEXT NOT NULL,
        canonical_args_json     TEXT NOT NULL,
        human_preview_text      TEXT NOT NULL,
        risk_level              TEXT NOT NULL CHECK (risk_level IN ('SAFE', 'CONFIRMATION_REQUIRED', 'DANGEROUS')),
        approval_method         TEXT CHECK (approval_method IS NULL OR approval_method IN ('UI_BUTTON', 'VOICE_AFFIRMATION', 'SYSTEM_POLICY')),
        approved_by             TEXT,
        resolved_by             TEXT,
        resolved_at_utc         REAL,
        reason                  TEXT NOT NULL DEFAULT '',
        status                  TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'CLAIMED', 'CONSUMED', 'FAILED_EXECUTION', 'EXPIRED', 'REVOKED')),
        process_instance_id     TEXT NOT NULL,
        created_at_utc          REAL NOT NULL,
        expires_at_utc          REAL NOT NULL,
        approved_at_utc         REAL,
        claimed_at_utc          REAL,
        claimed_by_lease_id     TEXT,
        claimed_by_attempt_id   TEXT,
        consumed_at_utc         REAL,
        revoked_at_utc          REAL,
        revocation_reason       TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS execution_attempts (
        attempt_id                TEXT PRIMARY KEY,
        task_id                   TEXT NOT NULL,
        lease_id                  TEXT NOT NULL,
        approval_id               TEXT UNIQUE,
        tool_name                 TEXT NOT NULL,
        operation                 TEXT NOT NULL DEFAULT '',
        canonical_resource_id     TEXT NOT NULL,
        canonical_arg_digest      TEXT NOT NULL,
        status                    TEXT NOT NULL DEFAULT 'PREPARING' CHECK (status IN ('PREPARING', 'CAPABILITY_ISSUED', 'INVOKING', 'SUCCEEDED', 'FAILED', 'OUTCOME_UNKNOWN')),
        process_instance_id       TEXT NOT NULL,
        capability_id             TEXT,
        capability_token_hash     TEXT,
        capability_expires_at_utc REAL,
        invoked_at_utc            REAL,
        completed_at_utc          REAL,
        error_type                TEXT,
        error_message             TEXT,
        reconciliation_status     TEXT CHECK (reconciliation_status IS NULL OR reconciliation_status IN ('RECONCILED_SUCCESS', 'RECONCILED_FAILURE', 'INCONCLUSIVE')),
        reconciled_at_utc         REAL,
        FOREIGN KEY(approval_id) REFERENCES trusted_approvals(approval_id) ON DELETE RESTRICT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS approval_audit_log (
        entry_id            INTEGER PRIMARY KEY AUTOINCREMENT,
        sequence_number     INTEGER NOT NULL UNIQUE,
        timestamp_utc       REAL NOT NULL,
        event_type          TEXT NOT NULL,
        task_id             TEXT NOT NULL,
        attempt_id          TEXT,
        approval_id         TEXT,
        process_instance_id TEXT NOT NULL,
        details_json        TEXT NOT NULL DEFAULT '{}',
        prev_hash           TEXT NOT NULL,
        entry_hash          TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS task_plans (
        plan_id    TEXT PRIMARY KEY,
        task_id    TEXT NOT NULL,
        version    INTEGER NOT NULL DEFAULT 1,
        status     TEXT NOT NULL DEFAULT 'VALIDATED',
        plan_data  TEXT NOT NULL DEFAULT '{}',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS task_dispatch_claims (
        claim_id        TEXT PRIMARY KEY,
        task_id         TEXT NOT NULL,
        step_id         TEXT NOT NULL DEFAULT '',
        attempt_id      TEXT NOT NULL,
        worker_id       TEXT NOT NULL,
        claim_timestamp REAL NOT NULL,
        lease_expiry    REAL NOT NULL,
        generation      INTEGER NOT NULL DEFAULT 1,
        status          TEXT NOT NULL DEFAULT 'CLAIMED',
        created_at      REAL NOT NULL,
        updated_at      REAL NOT NULL
    )
    """,
)

_BASE_INDEX_STATEMENTS = (
    "CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status)",
    "CREATE INDEX IF NOT EXISTS idx_canonical_tasks_status ON canonical_tasks(status)",
    "CREATE INDEX IF NOT EXISTS idx_canonical_tasks_session ON canonical_tasks(session_id)",
    "CREATE INDEX IF NOT EXISTS idx_canonical_tasks_conversation ON canonical_tasks(conversation_id)",
    "CREATE INDEX IF NOT EXISTS idx_te_task_owner ON task_executions(task_id, execution_owner)",
    "CREATE INDEX IF NOT EXISTS idx_te_task_event ON task_events(task_id, event_type)",
    "CREATE INDEX IF NOT EXISTS idx_btc_status ON browser_task_contexts(status)",
    "CREATE INDEX IF NOT EXISTS idx_btc_checkpoints_task ON browser_task_checkpoints(task_id)",
    "CREATE INDEX IF NOT EXISTS idx_bte_task ON browser_task_events(task_id)",
    "CREATE INDEX IF NOT EXISTS idx_ta_status ON trusted_approvals(status)",
    "CREATE INDEX IF NOT EXISTS idx_ta_task ON trusted_approvals(task_id)",
    "CREATE INDEX IF NOT EXISTS idx_ta_process ON trusted_approvals(process_instance_id)",
    "CREATE INDEX IF NOT EXISTS idx_ea_task ON execution_attempts(task_id)",
    "CREATE INDEX IF NOT EXISTS idx_ea_status ON execution_attempts(status)",
    "CREATE INDEX IF NOT EXISTS idx_ea_process ON execution_attempts(process_instance_id)",
    "CREATE INDEX IF NOT EXISTS idx_aal_sequence ON approval_audit_log(sequence_number)",
    "CREATE INDEX IF NOT EXISTS idx_tp_task ON task_plans(task_id)",
    "CREATE INDEX IF NOT EXISTS idx_tp_status ON task_plans(status)",
    "CREATE INDEX IF NOT EXISTS idx_tdc_task_step ON task_dispatch_claims(task_id, step_id)",
    "CREATE INDEX IF NOT EXISTS idx_tdc_status ON task_dispatch_claims(status)",
)


def _apply_base_tables(conn: sqlite3.Connection) -> None:
    for stmt in _BASE_TABLE_STATEMENTS:
        conn.execute(stmt)


def _apply_browser_context_columns(conn: sqlite3.Connection) -> None:
    cols = get_table_columns(conn, "browser_task_contexts")
    if not cols:
        return
    needed = {
        "status": "TEXT NOT NULL DEFAULT 'CREATED'",
        "profile_id": "TEXT NOT NULL DEFAULT ''",
        "context_id": "TEXT NOT NULL DEFAULT ''",
        "task_tab_id": "TEXT NOT NULL DEFAULT ''",
        "page_id": "TEXT NOT NULL DEFAULT ''",
        "page_interaction_mode": "TEXT NOT NULL DEFAULT 'AGENT_CONTROLLED'",
        "destination_verification": "TEXT NOT NULL DEFAULT '{}'",
        "platform_discovery": "TEXT NOT NULL DEFAULT '{}'",
        "observation_fingerprint": "TEXT NOT NULL DEFAULT ''",
    }
    for col_name, col_def in needed.items():
        if col_name not in cols:
            conn.execute(f"ALTER TABLE browser_task_contexts ADD COLUMN {col_name} {col_def}")


def _apply_canonical_task_versioning_columns(conn: sqlite3.Connection) -> None:
    cols = get_table_columns(conn, "canonical_tasks")
    if not cols:
        return
    needed = {
        "session_id": "TEXT NOT NULL DEFAULT ''",
        "conversation_id": "TEXT NOT NULL DEFAULT ''",
        "status": "TEXT NOT NULL DEFAULT 'CREATED'",
        "context_version": "INTEGER NOT NULL DEFAULT 1",
        "task_version": "INTEGER NOT NULL DEFAULT 1",
        "pending_input_schema": "TEXT NOT NULL DEFAULT '{}'",
        "waiting_since": "REAL",
        "resumable": "INTEGER NOT NULL DEFAULT 1",
    }
    for col_name, col_def in needed.items():
        if col_name not in cols:
            conn.execute(f"ALTER TABLE canonical_tasks ADD COLUMN {col_name} {col_def}")


def _apply_phase9d_approval_binding_columns(conn: sqlite3.Connection) -> None:
    cols = get_table_columns(conn, "trusted_approvals")
    if not cols:
        return
    needed = {
        "parent_task_id": "TEXT NOT NULL DEFAULT ''",
        "step_id": "TEXT NOT NULL DEFAULT ''",
        "plan_id": "TEXT NOT NULL DEFAULT ''",
        "plan_version": "TEXT NOT NULL DEFAULT ''",
        "attempt_id": "TEXT NOT NULL DEFAULT ''",
        "request_id": "TEXT NOT NULL DEFAULT ''",
        "confirmation_id": "TEXT NOT NULL DEFAULT ''",
        "resolved_by": "TEXT",
        "resolved_at_utc": "REAL",
        "reason": "TEXT NOT NULL DEFAULT ''",
    }
    for col_name, col_def in needed.items():
        if col_name not in cols:
            conn.execute(f"ALTER TABLE trusted_approvals ADD COLUMN {col_name} {col_def}")
    for stmt in _BASE_INDEX_STATEMENTS:
        conn.execute(stmt)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ta_parent ON trusted_approvals(parent_task_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_ta_session ON trusted_approvals(session_id)")


def _apply_phase9e_plan_versioning_and_modifications(conn: sqlite3.Connection) -> None:
    ct_cols = get_table_columns(conn, "canonical_tasks")
    if ct_cols:
        ct_needed = {
            "active_plan_id": "TEXT NOT NULL DEFAULT ''",
            "active_plan_version": "INTEGER NOT NULL DEFAULT 0",
            "modification_pending": "INTEGER NOT NULL DEFAULT 0",
            "pending_modification_id": "TEXT NOT NULL DEFAULT ''",
        }
        for col_name, col_def in ct_needed.items():
            if col_name not in ct_cols:
                conn.execute(f"ALTER TABLE canonical_tasks ADD COLUMN {col_name} {col_def}")

    tp_cols = get_table_columns(conn, "task_plans")
    if tp_cols:
        tp_needed = {
            "superseded_by_plan_id": "TEXT NOT NULL DEFAULT ''",
            "modification_request_id": "TEXT NOT NULL DEFAULT ''",
            "fenced_at": "REAL",
            "activated_at": "REAL",
            "is_active": "INTEGER NOT NULL DEFAULT 0",
            "reconciled_summary_json": "TEXT NOT NULL DEFAULT '{}'",
        }
        for col_name, col_def in tp_needed.items():
            if col_name not in tp_cols:
                conn.execute(f"ALTER TABLE task_plans ADD COLUMN {col_name} {col_def}")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_tp_one_active_per_task "
            "ON task_plans(task_id) WHERE is_active = 1"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tp_task_version ON task_plans(task_id, version)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS task_modification_requests (
            modification_request_id TEXT PRIMARY KEY,
            task_id                 TEXT NOT NULL,
            session_id              TEXT NOT NULL DEFAULT '',
            expected_plan_id        TEXT,
            expected_plan_version   INTEGER,
            status                  TEXT NOT NULL,
            request_json            TEXT NOT NULL DEFAULT '{}',
            result_json             TEXT NOT NULL DEFAULT '{}',
            created_at              REAL NOT NULL,
            updated_at              REAL NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_tmr_task ON task_modification_requests(task_id)")


TASK_APPROVAL_MIGRATIONS = (
    MigrationSpec(
        migration_id="001_task_approval_base_tables",
        logical_domain="task_approval",
        description="Create canonical task, orchestration, browser state, approval, attempt, and audit tables",
        apply=_apply_base_tables,
    ),
    MigrationSpec(
        migration_id="002_browser_task_context_columns",
        logical_domain="task_approval",
        description="Ensure browser_task_contexts carries profile, tab, and verification columns",
        apply=_apply_browser_context_columns,
    ),
    MigrationSpec(
        migration_id="003_canonical_task_versioning_columns",
        logical_domain="task_approval",
        description="Ensure canonical_tasks carries context_version, task_version, waiting_since, and resumable",
        apply=_apply_canonical_task_versioning_columns,
    ),
    MigrationSpec(
        migration_id="004_phase9d_approval_binding_columns",
        logical_domain="task_approval",
        description="Ensure trusted_approvals carries Phase 9D parent/step/plan bindings and indexes",
        apply=_apply_phase9d_approval_binding_columns,
    ),
    MigrationSpec(
        migration_id="005_phase9e_plan_versioning_and_modifications",
        logical_domain="task_approval",
        description="Add single active plan invariant, fencing columns, and modification request durability",
        apply=_apply_phase9e_plan_versioning_and_modifications,
    ),
)


def ensure_task_approval_schema(
    conn: sqlite3.Connection,
    *,
    lock: Optional[threading.RLock] = None,
) -> List[str]:
    """Run canonical TaskStateStore + ApprovalManager schema migrations."""
    return run_migrations(conn, TASK_APPROVAL_MIGRATIONS, lock=lock)


__all__ = ["TASK_APPROVAL_MIGRATIONS", "ensure_task_approval_schema"]
