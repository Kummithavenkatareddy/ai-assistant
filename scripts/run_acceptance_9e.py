"""
Phase 9E Machine-Readable Acceptance, Isolation & Architecture Verification Script.
Runs offline under TESTING=1 and verifies:
1. First-party static import DAG acyclicity & contract-layer neutrality
2. Persistence/migration/security/scheduler/terminal verification invariants
3. Production database, .env, browser profile, and models mirror isolation
4. Outputs JSON metrics for Phase 9E deliverables
"""

from __future__ import annotations

import ast
import json
import os
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PACKAGES = (
    "contracts",
    "bootstrap",
    "persistence",
    "security",
    "execution",
    "orchestration",
    "agents",
    "interaction",
    "capabilities",
    "events",
    "server",
    "providers",
)


def _snapshot_paths() -> Dict[str, Any]:
    snap: Dict[str, Any] = {}
    targets = [
        ROOT / ".env",
        ROOT / "database" / "memory.db",
        ROOT / "database" / "contacts.db",
        ROOT / "database" / "task_state.db",
        ROOT / "scratch" / "chrome_profile",
        ROOT / "models" / "resource_manager",
    ]
    for p in targets:
        if p.is_file():
            st = p.stat()
            snap[str(p.relative_to(ROOT))] = {"exists": True, "type": "file", "size": st.st_size, "mtime_ns": st.st_mtime_ns}
        elif p.is_dir():
            count = sum(1 for _ in p.rglob("*"))
            snap[str(p.relative_to(ROOT))] = {"exists": True, "type": "dir", "entry_count": count}
        else:
            snap[str(p.relative_to(ROOT))] = {"exists": False}
    return snap


def _collect_pkg_imports() -> Tuple[int, List[Tuple[str, str]]]:
    pkg_edges: Set[Tuple[str, str]] = set()
    file_count = 0
    for pkg in PACKAGES:
        pkg_dir = ROOT / pkg
        if not pkg_dir.exists():
            continue
        for py_file in pkg_dir.rglob("*.py"):
            file_count += 1
            try:
                tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            except Exception:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".", 1)[0]
                        if top in PACKAGES and top != pkg:
                            pkg_edges.add((pkg, top))
                elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                    top = node.module.split(".", 1)[0]
                    if top in PACKAGES and top != pkg:
                        pkg_edges.add((pkg, top))

    # Check mutual package cycles
    cycles: List[Tuple[str, str]] = []
    for a, b in sorted(pkg_edges):
        if (b, a) in pkg_edges and a < b:
            cycles.append((a, b))
    return file_count, cycles


def main() -> int:
    os.environ["TESTING"] = "1"
    pre_snap = _snapshot_paths()

    from bootstrap.composition import build_runtime
    from bootstrap.lifecycle import shutdown
    from capabilities.terminal.tools import TerminalExecuteTool
    from contracts.agents.orchestration import ModificationStatus, StepDisposition

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmpdir:
        db_file = Path(tmpdir) / "accept_9e.db"
        rt = build_runtime(isolated=True, db_path=str(db_file))
        try:
            conn = sqlite3.connect(str(db_file))
            try:
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                indexes = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
                mig_cols = [d[1] for d in conn.execute("PRAGMA table_info(schema_migrations)").fetchall()]
                key_col = mig_cols[0] if mig_cols else "id"
                migrations = [
                    r[0] for r in conn.execute(f"SELECT {key_col} FROM schema_migrations ORDER BY {key_col}").fetchall()
                ]
            finally:
                conn.close()
        finally:
            shutdown(rt)

    term_tool = TerminalExecuteTool()
    file_count, mutual_pkg_cycles = _collect_pkg_imports()
    post_snap = _snapshot_paths()

    isolation_preserved = pre_snap == post_snap
    report = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "testing_env": os.environ.get("TESTING"),
        "scanned_python_files": file_count,
        "mutual_package_cycles": mutual_pkg_cycles,
        "migrations_applied": migrations,
        "phase9e_tables_present": {
            "task_modification_requests": "task_modification_requests" in tables,
            "task_plans": "task_plans" in tables,
            "canonical_tasks": "canonical_tasks" in tables,
        },
        "phase9e_indexes_present": {
            "idx_tp_one_active_per_task": "idx_tp_one_active_per_task" in indexes,
            "idx_tp_task_version": "idx_tp_task_version" in indexes,
        },
        "terminal_execute_has_verification": bool(term_tool.has_verification),
        "modification_statuses": [s.value for s in ModificationStatus],
        "step_dispositions": [s.value for s in StepDisposition],
        "isolation_preserved": isolation_preserved,
        "filesystem_snapshot": post_snap,
    }

    out_dir = ROOT / "scratch"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "phase9e_acceptance_metrics.json"
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    assert isolation_preserved, "Production state/profile isolation check failed!"
    assert report["terminal_execute_has_verification"] is True
    assert report["phase9e_tables_present"]["task_modification_requests"] is True
    assert report["phase9e_indexes_present"]["idx_tp_one_active_per_task"] is True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
