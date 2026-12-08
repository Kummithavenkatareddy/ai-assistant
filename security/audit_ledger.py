"""
Audit ledger module for SAM Phase 1A Trusted Approval Architecture.

Provides an append-only, cryptographically hash-chained audit ledger
persisted in SQLite (approval_audit_log table).
"""

import hashlib
import json
import logging
import sqlite3
import time
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

GENESIS_HASH = "GENESIS_0000000000000000000000000000000000000000000000000000000000000000"


class SecurityAuditLedger:
    """
    Append-only, hash-chained audit logger.
    
    Guarantees:
    - Strict monotonic sequence numbering without gaps.
    - Cryptographic SHA-256 hash chaining (entry_hash depends on prev_hash and canonical payload).
    - Tamper-evident verification across all historical entries.
    """

    def __init__(self, genesis_hash: str = GENESIS_HASH):
        self.genesis_hash = genesis_hash

    @staticmethod
    def canonicalize_details(details: Optional[Dict[str, Any]]) -> str:
        """Deterministically serializes details dict to JSON with sorted keys and no whitespace."""
        if details is None:
            return "{}"
        return json.dumps(details, sort_keys=True, separators=(",", ":"), ensure_ascii=True)

    @classmethod
    def compute_entry_hash(
        cls,
        sequence_number: int,
        timestamp_utc: float,
        event_type: str,
        task_id: str,
        attempt_id: Optional[str],
        approval_id: Optional[str],
        process_instance_id: str,
        canonical_details_json: str,
        prev_hash: str,
    ) -> str:
        """
        Computes SHA-256 hex digest for an audit ledger entry.
        """
        payload = (
            f"{sequence_number}:"
            f"{timestamp_utc:.6f}:"
            f"{event_type}:"
            f"{task_id}:"
            f"{attempt_id or ''}:"
            f"{approval_id or ''}:"
            f"{process_instance_id}:"
            f"{canonical_details_json}:"
            f"{prev_hash}"
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def append_entry_in_tx(
        self,
        cursor: sqlite3.Cursor,
        event_type: str,
        task_id: str,
        attempt_id: Optional[str],
        approval_id: Optional[str],
        process_instance_id: str,
        details: Optional[Dict[str, Any]] = None,
        timestamp_utc: Optional[float] = None,
    ) -> int:
        """
        Appends an entry to approval_audit_log within an existing SQLite transaction.
        
        Must be called within an active transaction (e.g. BEGIN IMMEDIATE).
        Asserts cursor.rowcount == 1 on insert.
        """
        now = time.time() if timestamp_utc is None else timestamp_utc
        canonical_details = self.canonicalize_details(details)

        # Query latest entry to determine next sequence number and prev_hash
        cursor.execute(
            "SELECT sequence_number, entry_hash FROM approval_audit_log ORDER BY sequence_number DESC LIMIT 1"
        )
        last_row = cursor.fetchone()
        if last_row is None:
            sequence_number = 1
            prev_hash = self.genesis_hash
        else:
            sequence_number = last_row[0] + 1
            prev_hash = last_row[1]

        entry_hash = self.compute_entry_hash(
            sequence_number=sequence_number,
            timestamp_utc=now,
            event_type=event_type,
            task_id=task_id,
            attempt_id=attempt_id,
            approval_id=approval_id,
            process_instance_id=process_instance_id,
            canonical_details_json=canonical_details,
            prev_hash=prev_hash,
        )

        cursor.execute(
            """
            INSERT INTO approval_audit_log (
                sequence_number,
                timestamp_utc,
                event_type,
                task_id,
                attempt_id,
                approval_id,
                process_instance_id,
                details_json,
                prev_hash,
                entry_hash
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sequence_number,
                now,
                event_type,
                task_id,
                attempt_id,
                approval_id,
                process_instance_id,
                canonical_details,
                prev_hash,
                entry_hash,
            ),
        )

        if cursor.rowcount != 1:
            raise RuntimeError(
                f"Audit append failed: expected rowcount 1, got {cursor.rowcount}"
            )

        return sequence_number

    def append_entry(
        self,
        conn: sqlite3.Connection,
        event_type: str,
        task_id: str,
        attempt_id: Optional[str],
        approval_id: Optional[str],
        process_instance_id: str,
        details: Optional[Dict[str, Any]] = None,
        timestamp_utc: Optional[float] = None,
    ) -> int:
        """
        Appends an entry in a standalone immediate transaction on the given connection.
        """
        cursor = conn.cursor()
        cursor.execute("BEGIN IMMEDIATE;")
        try:
            seq = self.append_entry_in_tx(
                cursor=cursor,
                event_type=event_type,
                task_id=task_id,
                attempt_id=attempt_id,
                approval_id=approval_id,
                process_instance_id=process_instance_id,
                details=details,
                timestamp_utc=timestamp_utc,
            )
            cursor.execute("COMMIT;")
            return seq
        except Exception:
            cursor.execute("ROLLBACK;")
            raise

    def verify_audit_ledger_integrity(
        self, conn: sqlite3.Connection
    ) -> Tuple[bool, Optional[str]]:
        """
        Verifies the full cryptographic hash chain of the approval_audit_log table.
        
        Returns:
            (True, None) if the ledger is intact.
            (False, error_message) if sequence gap, reordering, tampering, or hash mismatch is detected.
        """
        cursor = conn.cursor()
        cursor.execute(
            """
            SELECT sequence_number, timestamp_utc, event_type, task_id,
                   attempt_id, approval_id, process_instance_id,
                   details_json, prev_hash, entry_hash
            FROM approval_audit_log
            ORDER BY sequence_number ASC
            """
        )
        rows = cursor.fetchall()
        if not rows:
            return True, None

        expected_seq = 1
        expected_prev_hash = self.genesis_hash

        for row in rows:
            seq = row[0]
            ts = row[1]
            event_type = row[2]
            task_id = row[3]
            attempt_id = row[4]
            approval_id = row[5]
            proc_id = row[6]
            details_json = row[7]
            prev_hash = row[8]
            entry_hash = row[9]

            # 1. Sequence continuity verification
            if seq != expected_seq:
                return (
                    False,
                    f"Sequence break detected: expected sequence {expected_seq}, found {seq}",
                )

            # 2. Hash-chain linkage verification
            if prev_hash != expected_prev_hash:
                return (
                    False,
                    f"Hash chain break at sequence {seq}: expected prev_hash {expected_prev_hash}, found {prev_hash}",
                )

            # 3. Cryptographic payload integrity verification
            recalculated_hash = self.compute_entry_hash(
                sequence_number=seq,
                timestamp_utc=ts,
                event_type=event_type,
                task_id=task_id,
                attempt_id=attempt_id,
                approval_id=approval_id,
                process_instance_id=proc_id,
                canonical_details_json=details_json,
                prev_hash=prev_hash,
            )

            if recalculated_hash != entry_hash:
                return (
                    False,
                    f"Cryptographic hash mismatch at sequence {seq}: computed {recalculated_hash}, found {entry_hash}",
                )

            expected_seq += 1
            expected_prev_hash = entry_hash

        return True, None

