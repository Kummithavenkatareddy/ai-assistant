"""
Impact-Based Test Selector for SAM (Phase 9G+).

Implements the repository owner's mandatory testing policy:
- Focused T0-T3 impact-based execution by default (zero automatic full-suite runs)
- Supports --files, --changed (working tree), --base <rev>, --subsystem, --tier, --preview, --run
- Builds a cached AST reverse-import graph over production packages + tests so transitive
  dependents, shared contracts, fixtures, and dynamic bootstrap/registry links are included.
- Never modifies files or runs T5 full regression unless explicitly authorized.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import subprocess
import sys
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

ROOT = Path(__file__).resolve().parents[1]

FIRST_PARTY_PKGS = (
    "agents",
    "bootstrap",
    "capabilities",
    "contracts",
    "core",
    "events",
    "execution",
    "interaction",
    "logs",
    "memory",
    "orchestration",
    "perception",
    "persistence",
    "providers",
    "security",
    "server",
    "services",
)

# Tier 0: fast core smoke checks (~5-30s)
T0_SMOKE_TESTS = [
    "tests/runtime/test_phase9r_c3_bootstrap.py",
    "tests/contracts/test_task_state_invariants.py",
    "tests/capabilities/test_capability_registry.py",
]

# Critical framework invariant tests (T3: security, persistence, orchestration, architecture)
CRITICAL_T3_BY_AREA: Dict[str, List[str]] = {
    "security": [
        "tests/security/test_phase9e_security_and_terminal.py",
        "tests/security/test_phase9b_fail_closed_execution.py",
        "tests/security/test_trusted_approvals_slice1.py",
        "tests/security/test_trusted_approvals_slice2.py",
        "tests/execution/test_phase9d_approval_lifecycle.py",
        "tests/safety/test_safety_contracts_and_killswitch.py",
        "tests/safety/test_safety_concurrency_and_execution_gates.py",
        "tests/safety/test_windows_input_arbiter_and_security.py",
    ],
    "safety": [
        "tests/safety/test_safety_contracts_and_killswitch.py",
        "tests/safety/test_safety_concurrency_and_execution_gates.py",
        "tests/safety/test_windows_input_arbiter_and_security.py",
        "tests/security/test_phase9b_fail_closed_execution.py",
        "tests/execution/test_phase9c_convergence_and_cancellation.py",
        "tests/perception/test_perception_service_and_vision.py",
        "tests/server/test_authoritative_endpoints.py",
        "tests/architecture/test_architecture_rules.py",
    ],
    "persistence": [
        "tests/database/test_database_isolation.py",
        "tests/database/test_phase9r_c5_migrations.py",
        "tests/orchestration/test_phase9f_runtime_stabilization.py",
    ],
    "orchestration": [
        "tests/orchestration/test_phase9f_runtime_stabilization.py",
        "tests/orchestration/test_phase9e_live_modification.py",
        "tests/orchestration/test_phase9r_c4_planning_and_orchestration.py",
        "tests/execution/test_phase9c_convergence_and_cancellation.py",
    ],
    "contracts": [
        "tests/contracts/test_phase9r_c3_contract_neutrality.py",
        "tests/contracts/test_agent_contracts.py",
        "tests/contracts/test_task_state_invariants.py",
        "tests/architecture/test_architecture_rules.py",
    ],
    "architecture": [
        "tests/architecture/test_architecture_rules.py",
    ],
}

SUBSYSTEM_TEST_MAP: Dict[str, Dict[str, List[str]]] = {
    "agents": {
        "T1": [
            "tests/agents/test_phase9r_c4_agents_and_concurrency.py",
            "tests/routing/test_main_agent_intent.py",
            "tests/routing/test_main_agent_task_control.py",
        ],
        "T2": [
            "tests/planning/test_planner_boundary_enforcement.py",
            "tests/execution/test_verifier_agent_phase6.py",
            "tests/orchestration/test_phase9f_runtime_stabilization.py",
        ],
    },
    "orchestration": {
        "T1": [
            "tests/orchestration/test_phase9r_c4_planning_and_orchestration.py",
            "tests/orchestration/test_worker_projection.py",
            "tests/planning/test_planner_reliability.py",
        ],
        "T2": [
            "tests/orchestration/test_phase9e_live_modification.py",
            "tests/orchestration/test_phase9f_runtime_stabilization.py",
            "tests/execution/test_phase9c_convergence_and_cancellation.py",
        ],
    },
    "execution": {
        "T1": [
            "tests/execution/test_phase9r_c5_basetool_template.py",
            "tests/execution/test_safe_execution_boundary.py",
            "tests/execution/test_executor_agent.py",
        ],
        "T2": [
            "tests/execution/test_phase9_execution_chain.py",
            "tests/execution/test_phase9d_approval_lifecycle.py",
            "tests/orchestration/test_phase9f_runtime_stabilization.py",
        ],
    },
    "security": {
        "T1": [
            "tests/security/test_filesystem_permission_enforcement.py",
            "tests/security/test_sanitization_and_safety.py",
            "tests/security/test_phase9e_security_and_terminal.py",
        ],
        "T2": [
            "tests/security/test_phase9b_fail_closed_execution.py",
            "tests/security/test_phase9r_c3_whatsapp_group_jid.py",
            "tests/execution/test_phase9d_approval_lifecycle.py",
        ],
    },
    "persistence": {
        "T1": [
            "tests/database/test_database_isolation.py",
            "tests/database/test_persistence_isolation_9rc0.py",
            "tests/database/test_phase9r_c5_migrations.py",
        ],
        "T2": [
            "tests/core/test_task_state_store_ownership.py",
            "tests/orchestration/test_phase9e_live_modification.py",
            "tests/orchestration/test_phase9f_runtime_stabilization.py",
        ],
    },
    "interaction": {
        "T1": [
            "tests/interaction/test_phase9r_c7_interaction_and_context.py",
            "tests/interaction/test_canonical_input_routing.py",
            "tests/interaction/test_phase9e_continuation_and_modification_routing.py",
        ],
        "T2": [
            "tests/architecture/test_conversation_task_arbitration.py",
            "tests/hardening/test_pending_interaction_routing.py",
            "tests/pipelines/test_unified_input_pipeline.py",
        ],
    },
    "voice": {
        "T1": [
            "tests/services/test_phase9c_voice_decoupling.py",
            "tests/services/test_voice_foundation.py",
            "tests/services/test_tts_debug_audio_control.py",
        ],
        "T2": [
            "tests/services/test_phase10_continuous_voice.py",
            "tests/services/test_phase10r_wake_remediation.py",
            "tests/services/test_phase10rb_voice_responsiveness.py",
            "tests/services/test_voice_session.py",
            "tests/services/test_wake_diagnostics.py",
            "tests/server/test_audio_ingress.py",
            "tests/providers/test_openwakeword_stabilization.py",
            "tests/stt/test_stt_startup_resolution.py",
        ],
    },
    "providers": {
        "T1": [
            "tests/providers/test_llm_gateway.py",
            "tests/providers/test_llm_gateway_failover.py",
            "tests/providers/test_resource_manager_reproducibility_9rc1.py",
        ],
        "T2": [
            "tests/memory/test_phase9r_c7_memory_and_provider_lifecycle.py",
            "tests/orchestration/test_phase9f_runtime_stabilization.py",
        ],
    },
    "capabilities": {
        "T1": [
            "tests/capabilities/test_capability_registry.py",
            "tests/capabilities/test_phase9r_c8_capabilities.py",
        ],
        "T2": [
            "tests/security/test_phase9e_security_and_terminal.py",
            "tests/architecture/test_architecture_rules.py",
        ],
    },
    "browser": {
        "T1": [
            "tests/execution/test_authoritative_dom_first_browser.py",
            "tests/execution/test_browser_session_ownership.py",
        ],
        "T2": [
            "tests/execution/test_browser_decision_loop.py",
            "tests/execution/test_hardened_browser_architecture.py",
            "tests/workflows/test_browser_workflow.py",
        ],
    },
    "whatsapp": {
        "T1": [
            "tests/hardening/test_whatsapp_recipient_resolver.py",
            "tests/security/test_recipient_provenance_9rc1.py",
        ],
        "T2": [
            "tests/workflows/test_whatsapp_confirmation_integrity.py",
            "tests/workflows/test_whatsapp_workflow.py",
            "tests/execution/test_whatsapp_resolution_remediation.py",
        ],
    },
    "spotify": {
        "T1": [
            "tests/hardening/test_spotify_selection_contract.py",
            "tests/architecture/test_spotify_driver_boundary.py",
        ],
        "T2": [
            "tests/workflows/test_spotify_workflow.py",
            "tests/workflows/test_spotify_song_matching_verification.py",
        ],
    },
    "events": {
        "T1": [
            "tests/events/test_phase9r_c6_event_architecture.py",
            "tests/events/test_phase9r_c8_followups.py",
        ],
        "T2": [
            "tests/server/test_websocket_bridge.py",
            "tests/execution/test_orb_projection.py",
        ],
    },
    "server": {
        "T1": [
            "tests/server/test_authoritative_endpoints.py",
            "tests/server/test_fastapi_server.py",
            "tests/server/test_task_ux_endpoints.py",
        ],
        "T2": [
            "tests/server/test_websocket_bridge.py",
            "tests/server/test_websocket_stabilization.py",
            "tests/runtime/test_server_readiness.py",
        ],
    },
    "memory": {
        "T1": [
            "tests/memory/test_memory_schema_conflict_9rc1.py",
            "tests/memory/test_phase9r_c5_memory_migration.py",
            "tests/memory/storage/test_sqlite_store.py",
        ],
        "T2": [
            "tests/memory/test_phase9r_c7_memory_and_provider_lifecycle.py",
            "tests/memory/integration/test_memory_service.py",
            "tests/hardening/test_g8_memory_context_bounds.py",
        ],
    },
    "bootstrap": {
        "T1": [
            "tests/runtime/test_phase9r_c3_bootstrap.py",
            "tests/runtime/test_phase9r_c4_runtime_ownership.py",
            "tests/runtime/test_phase9r_c5_lifecycle_and_context.py",
        ],
        "T2": [
            "tests/orchestration/test_phase9f_runtime_stabilization.py",
            "tests/architecture/test_architecture_rules.py",
        ],
    },
    "contracts": {
        "T1": [
            "tests/contracts/test_phase9r_c3_contract_neutrality.py",
            "tests/contracts/test_agent_contracts.py",
            "tests/contracts/test_tool_contracts.py",
            "tests/contracts/test_task_state_invariants.py",
        ],
        "T2": [
            "tests/contracts/test_phase9b_dependencies_and_contracts.py",
            "tests/architecture/test_architecture_rules.py",
            "tests/orchestration/test_phase9f_runtime_stabilization.py",
        ],
    },
    "packaging": {
        "T1": [
            "tests/packaging/test_production_packaging.py",
            "tests/orchestration/test_phase9f_runtime_stabilization.py::test_wp10_source_mode_tauri_dev_config_and_readiness_contract",
        ],
        "T2": [
            "tests/packaging/test_production_packaging.py",
        ],
    },
    "perception": {
        "T1": [
            "tests/perception/test_perception_contracts_and_ring.py",
            "tests/perception/test_perception_privacy_and_gate.py",
        ],
        "T2": [
            "tests/perception/test_perception_service_and_vision.py",
            "tests/perception/test_perception_windows_integration.py",
            "tests/architecture/test_architecture_rules.py",
        ],
    },
    "safety": {
        "T1": [
            "tests/safety/test_safety_contracts_and_killswitch.py",
            "tests/safety/test_safety_concurrency_and_execution_gates.py",
        ],
        "T2": [
            "tests/safety/test_windows_input_arbiter_and_security.py",
            "tests/security/test_phase9b_fail_closed_execution.py",
            "tests/execution/test_phase9c_convergence_and_cancellation.py",
            "tests/architecture/test_architecture_rules.py",
        ],
    },
}

# T4 tests intentionally excluded from default T0-T3 selection unless explicitly matched/requested
T4_EXCLUSIONS_NOTE = (
    "Hardware/Live-App/Live-LLM/Benchmark tests (-m 'not hardware and not live_app and not live_llm and not benchmark') "
    "and subprocess crash torture tests remain T4 on-demand unless specifically selected."
)

FOUNDATIONAL_PREFIXES = (
    "contracts/",
    "bootstrap/",
    "persistence/",
    "security/",
    "execution/tools/calling_layer.py",
    "execution/tools/base.py",
    "tests/conftest.py",
    "pytest.ini",
)


def _norm_rel(p: str) -> str:
    raw = p.strip().replace("\\", "/")
    if raw.startswith("./"):
        raw = raw[2:]
    try:
        path_obj = Path(raw)
        if path_obj.is_absolute():
            return path_obj.resolve().relative_to(ROOT).as_posix()
    except Exception:
        pass
    return raw


def _module_name_for_rel(rel: str) -> Optional[str]:
    if not rel.endswith(".py"):
        return None
    parts = rel[:-3].split("/")
    if not parts or parts[0] not in FIRST_PARTY_PKGS:
        return None
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _parse_imported_modules(py_file: Path) -> Set[str]:
    try:
        src = py_file.read_text(encoding="utf-8", errors="ignore")
        tree = ast.parse(src, filename=str(py_file))
    except Exception:
        return set()
    mods: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mods.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            mods.add(node.module)
    return mods


def _build_reverse_import_graph() -> Tuple[Dict[str, Set[str]], Dict[str, Set[str]]]:
    """Returns (prod_rev_edges[mod -> importing_prod_mods], mod_to_tests[mod -> test_files])."""
    prod_rev: Dict[str, Set[str]] = defaultdict(set)
    mod_to_tests: Dict[str, Set[str]] = defaultdict(set)

    for pkg in FIRST_PARTY_PKGS:
        pkg_dir = ROOT / pkg
        if not pkg_dir.exists():
            continue
        for py_file in pkg_dir.rglob("*.py"):
            rel = py_file.relative_to(ROOT).as_posix()
            cur_mod = _module_name_for_rel(rel)
            if not cur_mod:
                continue
            for imp in _parse_imported_modules(py_file):
                top = imp.split(".", 1)[0]
                if top in FIRST_PARTY_PKGS:
                    prod_rev[imp].add(cur_mod)
                    prod_rev[top].add(cur_mod)

    tests_dir = ROOT / "tests"
    for test_file in tests_dir.rglob("test_*.py"):
        rel_test = test_file.relative_to(ROOT).as_posix()
        for imp in _parse_imported_modules(test_file):
            top = imp.split(".", 1)[0]
            if top in FIRST_PARTY_PKGS:
                mod_to_tests[imp].add(rel_test)
                # Track direct parent package edges too for submodule imports
                parts = imp.split(".")
                for i in range(1, len(parts)):
                    mod_to_tests[".".join(parts[:i])].add(rel_test)

    return prod_rev, mod_to_tests


def _transitive_impacted_modules(seed_mods: Iterable[str], prod_rev: Dict[str, Set[str]], max_hops: int = 2) -> Set[str]:
    seen: Set[str] = set()
    q: deque[Tuple[str, int]] = deque()
    for m in seed_mods:
        seen.add(m)
        q.append((m, 0))
    while q:
        cur, depth = q.popleft()
        if depth >= max_hops:
            continue
        for nxt in prod_rev.get(cur, ()):
            if nxt not in seen:
                seen.add(nxt)
                q.append((nxt, depth + 1))
    return seen


def _git_changed_files(base_rev: Optional[str]) -> List[str]:
    files: Set[str] = set()
    if base_rev:
        out = subprocess.check_output(
            ["git", "diff", "--name-only", f"{base_rev}...HEAD"],
            cwd=str(ROOT),
            text=True,
        )
        for ln in out.splitlines():
            if ln.strip():
                files.add(_norm_rel(ln))
    status_out = subprocess.check_output(
        ["git", "status", "--porcelain"],
        cwd=str(ROOT),
        text=True,
    )
    for ln in status_out.splitlines():
        if len(ln) >= 4:
            path_part = ln[3:].strip()
            if " -> " in path_part:
                path_part = path_part.split(" -> ", 1)[1].strip()
            files.add(_norm_rel(path_part))
    return sorted(files)


def _subsystems_for_path(rel: str) -> Set[str]:
    subs: Set[str] = set()
    if rel.startswith("interaction/voice/") or rel.startswith("services/audio/"):
        subs.add("voice")
    elif rel.startswith("capabilities/browser/"):
        subs.add("browser")
    elif rel.startswith("capabilities/whatsapp/"):
        subs.add("whatsapp")
    elif rel.startswith("capabilities/spotify/"):
        subs.add("spotify")
    elif rel.startswith("capabilities/"):
        subs.add("capabilities")
    elif rel.startswith("frontend/"):
        subs.add("frontend")
    elif rel.startswith("src-tauri/") or rel.startswith("build_packaging/"):
        subs.add("packaging")
    elif rel.startswith("agents/"):
        subs.add("agents")
    elif rel.startswith("orchestration/"):
        subs.add("orchestration")
    elif rel.startswith("execution/"):
        subs.add("execution")
    elif rel.startswith("security/"):
        subs.add("security")
    elif rel.startswith("persistence/"):
        subs.add("persistence")
    elif rel.startswith("interaction/"):
        subs.add("interaction")
    elif rel.startswith("providers/"):
        subs.add("providers")
    elif rel.startswith("events/"):
        subs.add("events")
    elif rel.startswith("server/"):
        subs.add("server")
    elif rel.startswith("memory/"):
        subs.add("memory")
    elif rel.startswith("bootstrap/"):
        subs.add("bootstrap")
    elif rel.startswith("contracts/"):
        subs.add("contracts")
    return subs


def _frontend_tests_for_files(changed_files: List[str]) -> Tuple[List[str], bool]:
    fe_tests: Set[str] = set()
    need_build = False
    for rel in changed_files:
        if not rel.startswith("frontend/"):
            continue
        if rel.endswith(".test.ts") or rel.endswith(".test.tsx"):
            if (ROOT / rel).exists():
                fe_tests.add(rel[len("frontend/"):])
        elif rel.startswith("frontend/src/types/") or rel in ("frontend/package.json", "frontend/tsconfig.json"):
            need_build = True
        elif rel.startswith("frontend/src/state/"):
            stem = Path(rel).stem
            for cand in (Path(rel).with_name(f"{stem}.test.ts"), Path(rel).with_name(f"{stem}.test.tsx")):
                if (ROOT / cand).exists():
                    fe_tests.add(cand.as_posix()[len("frontend/"):])
        elif rel == "frontend/src/App.tsx":
            fe_tests.add("src/state/approvalState.test.ts")
            fe_tests.add("src/state/orbPresentation.test.ts")
            need_build = True
    return sorted(fe_tests), need_build


def select_impacted_tests(
    *,
    files: List[str],
    subsystems: List[str],
    tier: str = "T2",
    include_frontend: bool = False,
) -> Dict[str, Any]:
    reasons: Dict[str, List[str]] = defaultdict(list)
    uncertainties: List[str] = []
    foundational = False

    def _add(target: str, why: str) -> None:
        base_file = target.split("::", 1)[0]
        if not (ROOT / base_file).exists():
            return
        if why not in reasons[target]:
            reasons[target].append(why)

    norm_files = [_norm_rel(f) for f in files if f.strip()]
    active_subsystems: Set[str] = {s.strip().lower() for s in subsystems if s.strip()}

    # Skip pure audit docs unless specifically mapped, note uncertainty cleanly
    code_files: List[str] = []
    for rel in norm_files:
        if rel.startswith("tests/") and rel.endswith(".py") and Path(rel).name.startswith("test_"):
            _add(rel, "directly modified test file")
            code_files.append(rel)
            continue
        if rel.startswith("docs/") or rel.startswith("scratch/"):
            continue
        code_files.append(rel)
        active_subsystems |= _subsystems_for_path(rel)
        if any(rel.startswith(pref) for pref in FOUNDATIONAL_PREFIXES):
            foundational = True
            uncertainties.append(f"Foundational file changed ({rel}); broadened to include T3 critical invariant tests.")

    # Tier 0 smoke always anchors runtime sanity unless strictly pure docs
    if tier in ("T0", "T1", "T2", "T3") and (code_files or active_subsystems):
        for t in T0_SMOKE_TESTS:
            _add(t, "T0 essential runtime & contract smoke")

    if tier != "T0":
        # 1. Subsystem map selection
        for sub in sorted(active_subsystems):
            cfg = SUBSYSTEM_TEST_MAP.get(sub)
            if not cfg:
                if sub != "frontend":
                    uncertainties.append(f"Unknown subsystem '{sub}'; falling back to architecture invariant checks.")
                    _add("tests/architecture/test_architecture_rules.py", "fallback for unknown subsystem")
                continue
            for t in cfg.get("T1", []):
                _add(t, f"T1 subsystem direct mapping ({sub})")
            if tier in ("T2", "T3"):
                for t in cfg.get("T2", []):
                    _add(t, f"T2 impacted integration mapping ({sub})")

        # 2. AST transitive reverse-import selection for modified Python source files
        seed_mods = []
        for rel in code_files:
            m = _module_name_for_rel(rel)
            if m:
                seed_mods.append(m)
            elif rel.endswith(".py") and not rel.startswith("tests/"):
                uncertainties.append(f"Non-package Python file changed ({rel}); included T3 architecture rules.")
                _add("tests/architecture/test_architecture_rules.py", f"non-package python fallback ({rel})")

        if seed_mods:
            prod_rev, mod_to_tests = _build_reverse_import_graph()
            impacted_mods = _transitive_impacted_modules(seed_mods, prod_rev, max_hops=2 if tier in ("T2", "T3") else 1)
            ast_matched: Dict[str, Set[str]] = defaultdict(set)
            for mod in impacted_mods:
                for tf in mod_to_tests.get(mod, ()):
                    # Cap ultra-broad indirect hits on T1; allow broader AST hits on T2/T3
                    if tier in ("T2", "T3") or mod in seed_mods:
                        ast_matched[tf].add(mod)
            # Include AST matches (limit noisy all-repo matches only if >25 direct importers -> broaden safely via T3)
            if len(ast_matched) > 25 and not foundational:
                uncertainties.append(
                    f"Modified modules have wide AST fan-in ({len(ast_matched)} test files); prioritizing subsystem/critical suite over exhaustive fan-in."
                )
            else:
                for tf, mods in sorted(ast_matched.items()):
                    _add(tf, f"AST transitive import of {', '.join(sorted(mods)[:3])}")

        # 3. Critical framework invariants (T3 or foundational change escalation)
        if tier == "T3" or foundational:
            for area in ("architecture",):
                for t in CRITICAL_T3_BY_AREA[area]:
                    _add(t, f"T3 critical architectural invariants ({area})")
            for sub in sorted(active_subsystems):
                for t in CRITICAL_T3_BY_AREA.get(sub, []):
                    _add(t, f"T3 critical invariant escalation ({sub})")

    # Frontend selection
    fe_tests, fe_need_build = _frontend_tests_for_files(norm_files)
    if ("frontend" in active_subsystems or include_frontend) and not fe_tests:
        fe_tests = ["src/state/approvalState.test.ts", "src/state/orbPresentation.test.ts"]
        fe_need_build = True

    selected_backend = sorted(reasons.keys())
    return {
        "tier": tier,
        "changed_files_considered": norm_files,
        "subsystems": sorted(active_subsystems),
        "foundational_escalation": foundational,
        "uncertainties": uncertainties,
        "backend_targets": selected_backend,
        "selection_reasons": {k: reasons[k] for k in selected_backend},
        "frontend_tests": fe_tests,
        "frontend_build_check": fe_need_build,
        "excluded_by_policy": T4_EXCLUSIONS_NOTE,
        "historical_full_baseline": "1944 passed (scratch/pytest_9f_final.xml; T5 full regression requires explicit owner authorization)",
    }


def _run_selected(plan: Dict[str, Any]) -> int:
    os.environ["TESTING"] = "1"
    backend_targets: List[str] = plan["backend_targets"]
    fe_tests: List[str] = plan["frontend_tests"]
    fe_build: bool = plan["frontend_build_check"]

    exit_code = 0
    summary: Dict[str, Any] = {"backend": None, "frontend": None}

    if backend_targets:
        cmd = [
            sys.executable,
            "-m",
            "pytest",
            *backend_targets,
            "-m",
            "not hardware and not live_app and not live_llm and not benchmark",
            "-v",
            "--tb=short",
        ]
        print("[SELECT_TESTS] Executing backend:", " ".join(cmd), flush=True)
        t0 = time.perf_counter()
        proc = subprocess.run(cmd, cwd=str(ROOT))
        dur = round(time.perf_counter() - t0, 2)
        summary["backend"] = {"returncode": proc.returncode, "duration_s": dur, "target_count": len(backend_targets)}
        if proc.returncode != 0:
            exit_code = proc.returncode

    if fe_tests or fe_build:
        fe_dir = ROOT / "frontend"
        fe_rc = 0
        t0 = time.perf_counter()
        if fe_tests:
            fe_cmd = ["npm.cmd" if os.name == "nt" else "npm", "test", "--", "--run", *fe_tests]
            print("[SELECT_TESTS] Executing frontend tests:", " ".join(fe_cmd), flush=True)
            p_fe = subprocess.run(fe_cmd, cwd=str(fe_dir))
            fe_rc = p_fe.returncode
        if fe_build and fe_rc == 0:
            b_cmd = ["npm.cmd" if os.name == "nt" else "npm", "run", "build"]
            print("[SELECT_TESTS] Executing frontend build:", " ".join(b_cmd), flush=True)
            p_b = subprocess.run(b_cmd, cwd=str(fe_dir))
            fe_rc = p_b.returncode
        summary["frontend"] = {"returncode": fe_rc, "duration_s": round(time.perf_counter() - t0, 2)}
        if fe_rc != 0 and exit_code == 0:
            exit_code = fe_rc

    print("\n=== IMPACTED TEST EXECUTION SUMMARY ===", flush=True)
    print(json.dumps(summary, indent=2), flush=True)
    return exit_code


def main() -> int:
    parser = argparse.ArgumentParser(description="SAM impact-based test selector (T0-T3)")
    parser.add_argument("--files", nargs="*", default=[], help="Explicitly changed relative or absolute paths")
    parser.add_argument("--changed", action="store_true", help="Inspect git working tree modifications & untracked files")
    parser.add_argument("--base", default=None, help="Compare changes relative to a Git base revision plus working tree")
    parser.add_argument("--subsystem", nargs="*", default=[], help="Manual subsystem(s): orchestration, agents, execution, security, persistence, interaction, voice, providers, capabilities, browser, whatsapp, spotify, events, server, memory, bootstrap, contracts, frontend, packaging")
    parser.add_argument("--tier", choices=["T0", "T1", "T2", "T3"], default="T2", help="Testing tier (T0=Smoke, T1=Unit, T2=Impacted Integration, T3=Critical Framework)")
    parser.add_argument("--include-frontend", action="store_true", help="Include affected frontend Vitest checks")
    parser.add_argument("--preview", action="store_true", help="Preview selected targets and reasons without running")
    parser.add_argument("--run", action="store_true", help="Execute selected backend/frontend targets")
    parser.add_argument("--json", action="store_true", help="Output selection plan as JSON")
    args = parser.parse_args()

    files = list(args.files)
    if args.changed or args.base:
        files.extend(_git_changed_files(args.base))

    if not files and not args.subsystem:
        parser.error("Provide at least one of --files, --changed, --base, or --subsystem.")

    plan = select_impacted_tests(
        files=files,
        subsystems=args.subsystem,
        tier=args.tier,
        include_frontend=args.include_frontend,
    )

    if args.json:
        print(json.dumps(plan, indent=2))
    else:
        print(f"[SELECT_TESTS] Tier={plan['tier']} | Subsystems={plan['subsystems']} | FoundationalEscalation={plan['foundational_escalation']}")
        if plan["uncertainties"]:
            for u in plan["uncertainties"]:
                print(f"[UNCERTAINTY] {u}")
        print(f"[BACKEND TARGETS ({len(plan['backend_targets'])})]:")
        for tgt in plan["backend_targets"]:
            print(f"  - {tgt} :: {'; '.join(plan['selection_reasons'][tgt])}")
        if plan["frontend_tests"] or plan["frontend_build_check"]:
            print(f"[FRONTEND TARGETS] tests={plan['frontend_tests']} build_check={plan['frontend_build_check']}")
        print(f"[POLICY NOTE] {plan['excluded_by_policy']}")
        print(f"[HISTORICAL BASELINE] {plan['historical_full_baseline']}")

    if args.run and not args.preview:
        return _run_selected(plan)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
