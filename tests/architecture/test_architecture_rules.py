"""
Architecture verification tests.
Protects the codebase against reintroducing legacy root packages, upward imports,
or ambiguous subsystem boundaries.
"""

import os
import ast
import functools
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent

DELETED_LEGACY_PACKAGES = [
    "actions", "brain", "ai", "assistant", "task_context",
    "browser", "whatsapp", "vision", "wakeword", "voice_runtime", "speech"
]

CANONICAL_PROD_DIRS = [
    "agents", "bootstrap", "contracts", "core", "events", "interaction", "orchestration", "workflows", "capabilities",
    "execution", "perception", "persistence", "services", "pipelines", "providers", "memory",
    "database", "models", "security", "infrastructure", "config", "ui", "tools"
]


RETIRED_LEGACY_FILES = (
    "core/workflow_context.py",
    "core/workflow_engine.py",
    "core/workflow_planner.py",
    "core/intent_router.py",
    "workflows/whatsapp/langgraph_workflow.py",
    "services/action_executor.py",
    "infrastructure/__init__.py",
    "core/harness/__init__.py",
    "core/harness/harness.py",
    "core/llm_router.py",
    "core/coordinator/__init__.py",
    "core/coordinator/coordinator.py",
    "core/coordinator/interfaces.py",
    "core/coordinator/results.py",
    "core/coordinator/router.py",
    "core/integration/__init__.py",
    "core/integration/runtime.py",
    "core/integration/production_adapter.py",
    "core/integration/controlled_adapters.py",
    "core/executive_agent.py",
    "core/task_scheduler.py",
    "core/fast_router.py",
    "core/multi_level_decision_router.py",
    "core/planner/task_graph_planner.py",
    "contracts/agents/coordinator.py",
    "core/goal.py",
    "core/agent_pool.py",
    "core/conversation_task_router.py",
    "core/app_intelligence.py",
    "core/hardware_inspector.py",
    "core/interfaces/assistant_interface.py",
    "core/llm_providers/ollama_client.py",
    "services/greeting_engine.py",
    "services/vision/vision_actions.py",
    "workflows/cross_app/workflow.py",
    "scripts/phase_c_compound_smoke_test.py",
    "scripts/runtime_hardening_smoke_test.py",
    "scripts/smoke_test_deterministic_g2.py",
    "scripts/smoke_test_g2_canonical_open_app.py",
    "scripts/smoke_test_g6_waiting_timeout.py",
    "scripts/smoke_test_hardware_spotify_real.py",
    "scripts/smoke_test_native_apps.py",
    "scripts/smoke_test_production_main_pipeline.py",
    "scripts/smoke_test_reliability_phase.py",
    "scripts/validate_execution_routing_runtime.py",
    "scripts/validate_phase_a_runtime.py",
    "scripts/validate_task_ownership_runtime.py",
    "scripts/verify_execution_flow_smoke.py",
    "scripts/verify_real_hardware_transport.py",
    "scripts/verify_spotify_acceptance_real.py",
    "core/execution_failure.py",
    "core/task_lifecycle.py",
    "providers/tts/kokoro_tts.py",
)


def test_no_legacy_root_packages_exist():
    """Verify that none of the deleted legacy root packages exist as directories."""
    for pkg in DELETED_LEGACY_PACKAGES:
        pkg_path = ROOT / pkg
        assert not pkg_path.exists(), f"Legacy root package '{pkg}' must not exist!"


def test_no_retired_legacy_files_exist():
    """Verify that Phase 9R-C2 retired legacy files remain absent."""
    missing_check = [rel for rel in RETIRED_LEGACY_FILES if (ROOT / rel).exists()]
    assert not missing_check, f"Retired legacy file(s) resurrected: {missing_check}"


def test_no_legacy_package_imports_in_production():
    """Verify that no production Python file imports from deleted legacy packages."""
    violations = []
    
    for folder in CANONICAL_PROD_DIRS:
        folder_path = ROOT / folder
        if not folder_path.exists():
            continue
        for root, _, files in os.walk(folder_path):
            for file in files:
                if file.endswith(".py"):
                    fp = Path(root) / file
                    with open(fp, "r", encoding="utf-8") as f:
                        for lineno, line in enumerate(f, 1):
                            # Exclude docstrings/comments and match exact import statements
                            for pkg in DELETED_LEGACY_PACKAGES:
                                if re.search(rf"^\s*(from|import)\s+{pkg}(\.|\s|$)", line):
                                    violations.append((str(fp.relative_to(ROOT)), lineno, line.strip()))
                                    
    assert not violations, f"Found imports of legacy packages: {violations}"


def test_dependency_direction_providers_do_not_import_orchestration():
    """Providers must not import orchestration or workflows."""
    providers_dir = ROOT / "providers"
    if not providers_dir.exists():
        return
        
    violations = []
    for root, _, files in os.walk(providers_dir):
        for file in files:
            if file.endswith(".py"):
                fp = Path(root) / file
                with open(fp, "r", encoding="utf-8") as f:
                    for lineno, line in enumerate(f, 1):
                        if re.search(r"^\s*(from|import)\s+(orchestration|workflows)(\.|\s|$)", line):
                            violations.append((str(fp.relative_to(ROOT)), lineno, line.strip()))
                            
    assert not violations, f"Providers violate dependency direction: {violations}"


# Phase 9R-C3: All 8 lazy runtime imports inside contracts/ have been eliminated.
# - contracts/agents/planning.py: PlannedTask/PlannerOutput moved to contracts/planner.py
# - contracts/timeouts.py: ConfigManager replaced by resolver-callback pattern
# - contracts/tool.py: BaseTool security imports moved to execution/tools/base.py
REVIEWED_CONTRACTS_LAZY_RUNTIME_IMPORTS = {}


def test_dependency_direction_contracts_are_runtime_neutral():
    """Contracts must have zero top-level runtime imports and zero unreviewed lazy runtime imports."""
    contracts_dir = ROOT / "contracts"
    if not contracts_dir.exists():
        return

    runtime_tops = {"agents", "orchestration", "workflows", "execution", "services", "pipelines", "providers", "core", "ui", "security", "bootstrap"}
    top_violations = []
    lazy_violations = []
    observed_lazy = set()
    for root, _, files in os.walk(contracts_dir):
        for file in files:
            if file.endswith(".py"):
                fp = Path(root) / file
                rel = fp.relative_to(ROOT).as_posix()
                try:
                    tree, imports = _extract_all_ast_imports(fp, rel)
                    for node in tree.body:
                        # Top-level statements only (not inside if TYPE_CHECKING:)
                        if isinstance(node, ast.Import):
                            for alias in node.names:
                                if alias.name.split('.')[0] in runtime_tops:
                                    top_violations.append((rel, node.lineno, alias.name))
                        elif isinstance(node, ast.ImportFrom):
                            if node.module and node.module.split('.')[0] in runtime_tops:
                                top_violations.append((rel, node.lineno, node.module))
                    for lineno, mod, sym, scope, in_tc in imports:
                        if not in_tc and mod.split(".")[0] in runtime_tops:
                            key = (rel, mod, sym, scope)
                            observed_lazy.add(key)
                            if key not in REVIEWED_CONTRACTS_LAZY_RUNTIME_IMPORTS:
                                lazy_violations.append((rel, lineno, mod, sym, scope))
                except Exception as e:
                    top_violations.append((rel, 0, str(e)))

    assert not top_violations, f"Contracts must be top-level runtime-neutral: {top_violations}"
    assert not lazy_violations, f"Unreviewed lazy runtime import(s) in contracts/: {lazy_violations}"


# ---------------------------------------------------------------------------
# Phase 9R-C1 AST Architecture Guardrails, Legacy Anti-Resurrection & Cycle Baseline
# ---------------------------------------------------------------------------

RETIREMENT_LEGACY_MODULES = (
    "core.executive_agent",
    "core.task_scheduler",
    "core.harness.harness",
    "core.harness",
    "services.action_executor",
    "core.fast_router",
    "core.intent_router",
    "core.llm_router",
    "core.multi_level_decision_router",
    "core.workflow_engine",
    "core.workflow_planner",
    "core.workflow_context",
    "workflows.whatsapp.langgraph_workflow",
    "core.coordinator.coordinator",
    "core.coordinator",
    "core.integration",
    "execution.legacy",
    "core.planner.task_graph_planner",
    "contracts.agents.coordinator",
    "core.goal",
)

# After Phase 9R-C2.3 retirement, zero legacy allowlist entries remain in production/scripts ASTs.
REVIEWED_LEGACY_IMPORT_ALLOWLIST = {}

# Phase 9R-C5: All 21 grandfathered BaseTool.execute overrides have been migrated to _do_execute.
REVIEWED_BASETOOL_EXECUTE_ALLOWLIST = {}
REVIEWED_BASETOOL_EXECUTE_OVERRIDES = frozenset(REVIEWED_BASETOOL_EXECUTE_ALLOWLIST.keys())

_FIRST_PARTY_NON_TEST_DIRS = (
    "agents", "bootstrap", "contracts", "core", "events", "execution", "interaction", "security", "persistence", "providers",
    "capabilities", "orchestration", "workflows", "memory", "pipelines",
    "services", "server", "config", "logs", "scripts", "tools",
    "utils", "infrastructure", "build_packaging",
)


def _iter_first_party_non_test_py():
    for root_py in sorted(ROOT.glob("*.py")):
        yield root_py
    for top in _FIRST_PARTY_NON_TEST_DIRS:
        top_dir = ROOT / top
        if not top_dir.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(top_dir):
            dirnames[:] = [d for d in dirnames if d not in ("__pycache__", ".git", "node_modules")]
            for fn in sorted(filenames):
                if fn.endswith(".py"):
                    yield Path(dirpath) / fn


def _resolve_relative_module(rel_posix: str, module: str, level: int) -> str:
    if level == 0:
        return module or ""
    parts = rel_posix[:-3].split("/")
    base = parts[: max(0, len(parts) - level)]
    return ".".join(base + ([module] if module else []))


@functools.lru_cache(maxsize=None)
def _parse_ast_cached(abs_path_str: str, mtime_ns: int, rel_posix: str):
    text = Path(abs_path_str).read_text(encoding="utf-8-sig", errors="replace")
    return ast.parse(text, filename=rel_posix)


def _get_cached_tree(fp: Path, rel_posix: str):
    st = fp.stat()
    return _parse_ast_cached(str(fp.resolve()), st.st_mtime_ns, rel_posix)


@functools.lru_cache(maxsize=None)
def _extract_imports_cached(abs_path_str: str, mtime_ns: int, rel_posix: str):
    tree = _parse_ast_cached(abs_path_str, mtime_ns, rel_posix)
    results = []

    class _ImportVisitor(ast.NodeVisitor):
        def __init__(self):
            self.in_type_checking = False
            self.scope = []

        def visit_FunctionDef(self, node):
            self.scope.append(f"def:{node.name}")
            self.generic_visit(node)
            self.scope.pop()

        def visit_AsyncFunctionDef(self, node):
            self.scope.append(f"async_def:{node.name}")
            self.generic_visit(node)
            self.scope.pop()

        def visit_ClassDef(self, node):
            self.scope.append(f"class:{node.name}")
            self.generic_visit(node)
            self.scope.pop()

        def visit_If(self, node):
            test = node.test
            is_tc = (
                (isinstance(test, ast.Name) and test.id == "TYPE_CHECKING")
                or (isinstance(test, ast.Attribute) and test.attr == "TYPE_CHECKING")
            )
            prev = self.in_type_checking
            if is_tc:
                self.in_type_checking = True
            self.generic_visit(node)
            self.in_type_checking = prev

        def visit_Import(self, node):
            scope_path = "/".join(self.scope) or "<module>"
            for alias in node.names:
                results.append((node.lineno, alias.name, "*", scope_path, self.in_type_checking))

        def visit_ImportFrom(self, node):
            resolved = _resolve_relative_module(rel_posix, node.module or "", node.level)
            if resolved:
                scope_path = "/".join(self.scope) or "<module>"
                for alias in node.names:
                    results.append((node.lineno, resolved, alias.name, scope_path, self.in_type_checking))

    _ImportVisitor().visit(tree)
    return tree, tuple(results)


def _extract_all_ast_imports(fp: Path, rel_posix: str):
    st = fp.stat()
    tree, imports = _extract_imports_cached(str(fp.resolve()), st.st_mtime_ns, rel_posix)
    return tree, list(imports)


def test_no_unauthorized_legacy_imports_in_production_ast():
    """All AST imports (plus dynamic import string literals) to legacy modules require exact 4-tuple allowlist."""
    for key, meta in REVIEWED_LEGACY_IMPORT_ALLOWLIST.items():
        assert isinstance(key, tuple) and len(key) == 4, f"Malformed allowlist key: {key}"
        assert isinstance(meta, tuple) and len(meta) == 2 and meta[0] and meta[1] in {"9R-C2.1", "9R-C2.2", "9R-C2.3"}, (
            f"Invalid allowlist metadata for {key}: {meta}"
        )

    violations = []
    sorted_legacy = sorted(RETIREMENT_LEGACY_MODULES, key=len, reverse=True)
    for fp in _iter_first_party_non_test_py():
        rel = fp.relative_to(ROOT).as_posix()
        tree, imports = _extract_all_ast_imports(fp, rel)
        for lineno, mod, sym, scope, _in_tc in imports:
            for leg in sorted_legacy:
                if mod == leg or mod.startswith(leg + "."):
                    if (rel, mod, sym, scope) not in REVIEWED_LEGACY_IMPORT_ALLOWLIST:
                        violations.append((rel, lineno, mod, sym, scope))
                    break
        # Reject unallowlisted dynamic import_module / __import__ calls targeting retired modules
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                fn_name = ast.unparse(node.func)
                if fn_name.endswith(("import_module", "__import__")):
                    target = node.args[0].value
                    if any(target == leg or target.startswith(leg + ".") for leg in sorted_legacy):
                        violations.append((rel, node.lineno, target, "<dynamic>", "<call>"))
    assert not violations, f"Unauthorized legacy module import(s) detected: {violations}"


def test_no_models_resource_manager_references_anywhere():
    """No production or test file may import removed models.resource_manager path after 9R-C1 relocation."""
    violations = []
    for base in _iter_first_party_non_test_py():
        rel = base.relative_to(ROOT).as_posix()
        _, imports = _extract_all_ast_imports(base, rel)
        for lineno, mod, _sym, _scope, _in_tc in imports:
            if mod == "models.resource_manager" or mod.startswith("models.resource_manager."):
                violations.append((rel, lineno, mod))
    for fp in (ROOT / "tests").rglob("*.py"):
        rel = fp.relative_to(ROOT).as_posix()
        if rel == "tests/architecture/test_architecture_rules.py":
            continue
        _, imports = _extract_all_ast_imports(fp, rel)
        for lineno, mod, _sym, _scope, _in_tc in imports:
            if mod == "models.resource_manager" or mod.startswith("models.resource_manager."):
                violations.append((rel, lineno, mod))
    assert not violations, f"Stale models.resource_manager import(s): {violations}"


def test_security_boundary_purity_ast():
    """security/ modules must have zero execution.* imports and never spawn subprocesses in policy evaluators."""
    allowed_security_exec_edges = frozenset()
    violations = []
    for fp in sorted((ROOT / "security").glob("*.py")):
        rel = fp.relative_to(ROOT).as_posix()
        _, imports = _extract_all_ast_imports(fp, rel)
        for lineno, mod, _sym, _scope, _in_tc in imports:
            if mod.startswith("execution.") and (rel, mod) not in allowed_security_exec_edges:
                violations.append((rel, lineno, mod))
            if mod == "subprocess" or mod.startswith("subprocess.") or mod in ("uiautomation", "pyautogui"):
                violations.append((rel, lineno, mod))
    assert not violations, f"Security boundary violation(s): {violations}"


def test_persistence_no_hardcoded_db_paths_in_code_ast():
    """Non-test Python code must not embed hardcoded database/*.db literals outside docstrings."""
    violations = []
    pattern = re.compile(r"database[/\\\\](memory|contacts|sam_core)\.db")
    for fp in _iter_first_party_non_test_py():
        rel = fp.relative_to(ROOT).as_posix()
        if rel in ("persistence/database.py", "core/session/contracts.py", "interaction/sessions/contracts.py"):
            continue
        tree = _get_cached_tree(fp, rel)
        docstring_nodes = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant):
                    if isinstance(node.body[0].value.value, str):
                        docstring_nodes.add(id(node.body[0].value))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstring_nodes:
                if pattern.search(node.value):
                    violations.append((rel, getattr(node, "lineno", 0), node.value))
    assert not violations, f"Hardcoded database path literal(s) outside persistence/database.py: {violations}"


def test_basetool_subclasses_do_not_introduce_new_execute_overrides():
    """New BaseTool subclasses must implement _do_execute rather than overriding BaseTool.execute."""
    for key, meta in REVIEWED_BASETOOL_EXECUTE_ALLOWLIST.items():
        assert isinstance(meta, tuple) and len(meta) == 2 and meta[0] == "9R-C5" and meta[1]

    violations = []
    observed = set()
    for fp in _iter_first_party_non_test_py():
        rel = fp.relative_to(ROOT).as_posix()
        tree = _get_cached_tree(fp, rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                if any("BaseTool" in ast.unparse(b) for b in node.bases):
                    for item in node.body:
                        if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == "execute":
                            observed.add((rel, node.name))
                            if (rel, node.name) not in REVIEWED_BASETOOL_EXECUTE_OVERRIDES:
                                violations.append((rel, item.lineno, node.name))
    assert not violations, f"New BaseTool.execute override(s) forbidden: {violations}"
    assert observed == REVIEWED_BASETOOL_EXECUTE_OVERRIDES, (
        f"Stale REVIEWED_BASETOOL_EXECUTE_ALLOWLIST entry(ies): {REVIEWED_BASETOOL_EXECUTE_OVERRIDES - observed}"
    )


def test_dependency_cycle_scc_baseline_does_not_grow():
    """Runtime internal import strongly connected components must not exceed documented 9R-C1 baseline."""
    first_party_tops = {
        "agents", "bootstrap", "contracts", "core", "events", "execution", "interaction", "security", "persistence", "providers",
        "memory", "perception", "pipelines", "services", "server", "config", "logs", "workflows", "utils", "main",
    }
    mod_map = {}
    edges = {}
    for fp in _iter_first_party_non_test_py():
        rel = fp.relative_to(ROOT).as_posix()
        parts = rel[:-3].split("/")
        mod_parts = parts[:-1] if parts[-1] == "__init__" else parts
        mod_name = ".".join(mod_parts)
        if mod_name:
            mod_map[mod_name] = (fp, rel)

    for mod_name, (fp, rel) in mod_map.items():
        _, imports = _extract_all_ast_imports(fp, rel)
        edges[mod_name] = set()
        for _lineno, imp, _sym, _scope, in_tc in imports:
            if in_tc or imp.split(".")[0] not in first_party_tops:
                continue
            target = imp
            while target and target not in mod_map and "." in target:
                target = target.rsplit(".", 1)[0]
            if target in mod_map and target != mod_name:
                edges[mod_name].add(target)

    total_edges = sum(len(v) for v in edges.values())
    assert total_edges > 0, "Module import graph unexpectedly empty"

    idx_counter = [0]
    indices = {}
    lowlink = {}
    stack = []
    on_stack = set()
    sccs = []

    def _strongconnect(v: str):
        indices[v] = lowlink[v] = idx_counter[0]
        idx_counter[0] += 1
        stack.append(v)
        on_stack.add(v)
        for w in sorted(edges.get(v, ())):
            if w not in indices:
                _strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])
        if lowlink[v] == indices[v]:
            comp = []
            while True:
                w = stack.pop()
                on_stack.remove(w)
                comp.append(w)
                if w == v:
                    break
            if len(comp) > 1:
                sccs.append(sorted(comp))

    for m in sorted(mod_map):
        if m not in indices:
            _strongconnect(m)

    # Pure structural layers introduced/hardened in 9R-C3 / 9R-C4 / 9R-C6 must stay acyclic
    cycle_members = {m for comp in sccs for m in comp}
    forbidden_cycle_prefixes = ("contracts.", "bootstrap.", "events.")
    cycle_violations = sorted(m for m in cycle_members if m.startswith(forbidden_cycle_prefixes))
    assert not cycle_violations, f"Pure contract/bootstrap/events modules must never participate in cycles: {cycle_violations}"

    max_scc = max((len(c) for c in sccs), default=0)
    assert max_scc <= 46, f"Largest dependency SCC regrew above 9R-C9 ceiling (46): {max_scc}"

    non_giant_sccs = {tuple(c) for c in sccs if len(c) < 10}
    expected_small = {
        (
            "capabilities.browser.discovery",
            "capabilities.browser.generic_engine",
            "capabilities.browser.navigation_lifecycle",
            "capabilities.browser.observation_provider",
            "capabilities.browser.task_manager",
        ),
        ("interaction.voice.tts", "services.audio.audio_output", "services.audio.audio_runtime"),
        ("memory.episodic_memory", "memory.memory_manager"),
        ("core.desktop_context_manager", "core.vision_manager"),
    }
    assert non_giant_sccs <= expected_small, f"Unexpected new dependency cycle(s): {non_giant_sccs - expected_small}"


def test_dependency_direction_phase9r_c4_boundaries():
    """Enforce Phase 9R-C4 canonical ownership, directionality, and single-authority invariants."""
    violations = []

    # 1. agents/ must never import server/, ui/, pipelines/ or spawn ad-hoc ThreadPoolExecutor
    for fp in sorted((ROOT / "agents").rglob("*.py")):
        rel = fp.relative_to(ROOT).as_posix()
        tree, imports = _extract_all_ast_imports(fp, rel)
        for lineno, mod, _sym, _scope, _in_tc in imports:
            top = mod.split(".")[0]
            if top in ("server", "ui", "pipelines"):
                violations.append((rel, lineno, f"forbidden import {mod}"))
        if rel != "agents/_concurrency.py":
            for lineno, mod, sym, _scope, _in_tc in imports:
                if mod == "concurrent.futures" and sym == "ThreadPoolExecutor":
                    violations.append((rel, lineno, "ad-hoc ThreadPoolExecutor forbidden outside agents/_concurrency.py"))

    # 2. Core orchestration/ modules must never import ui/, server/, conversation_task_router, or execution.drivers.* (excluding legacy fast_path/)
    for fp in sorted((ROOT / "orchestration").rglob("*.py")):
        rel = fp.relative_to(ROOT).as_posix()
        _, imports = _extract_all_ast_imports(fp, rel)
        for lineno, mod, _sym, _scope, _in_tc in imports:
            top = mod.split(".")[0]
            if top in ("ui", "server") or mod == "core.conversation_task_router":
                violations.append((rel, lineno, f"forbidden orchestration import {mod}"))
            if not rel.startswith("orchestration/fast_path/") and mod.startswith("execution.drivers"):
                violations.append((rel, lineno, f"orchestration must not import driver module {mod}"))

    # 3. server/ must not import execution.drivers directly
    for fp in sorted((ROOT / "server").rglob("*.py")):
        rel = fp.relative_to(ROOT).as_posix()
        _, imports = _extract_all_ast_imports(fp, rel)
        for lineno, mod, _sym, _scope, _in_tc in imports:
            if mod.startswith("execution.drivers"):
                violations.append((rel, lineno, f"server must not import driver module {mod}"))

    # 4. Unique class definitions for Orchestrator & DeterministicScheduler
    orch_defs = []
    sched_defs = []
    for fp in _iter_first_party_non_test_py():
        rel = fp.relative_to(ROOT).as_posix()
        tree = _get_cached_tree(fp, rel)
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                if node.name == "Orchestrator":
                    orch_defs.append(rel)
                elif node.name == "DeterministicScheduler":
                    sched_defs.append(rel)
    assert orch_defs == ["orchestration/orchestrator.py"], f"Unexpected Orchestrator definitions: {orch_defs}"
    assert sched_defs == ["orchestration/scheduling/scheduler.py"], f"Unexpected DeterministicScheduler definitions: {sched_defs}"

    assert not violations, f"Phase 9R-C4 boundary violations: {violations}"


def test_dependency_direction_phase9r_c5_boundaries():
    """Enforce Phase 9R-C5 execution, persistence, migration, and security boundaries."""
    violations = []

    # 1. persistence/ must never import agents/, orchestration/, workflows/, server/, ui/, pipelines/, capabilities/, or execution/
    forbidden_persistence_tops = {
        "agents", "orchestration", "workflows", "server", "ui", "pipelines", "capabilities", "execution",
    }
    for fp in sorted((ROOT / "persistence").rglob("*.py")):
        rel = fp.relative_to(ROOT).as_posix()
        _, imports = _extract_all_ast_imports(fp, rel)
        for lineno, mod, _sym, _scope, _in_tc in imports:
            top = mod.split(".")[0]
            if top in forbidden_persistence_tops:
                violations.append((rel, lineno, f"forbidden persistence import {mod}"))

    # 2. Schema ALTER TABLE / PRAGMA table_info migrations must live exclusively in persistence/migrations/
    for fp in _iter_first_party_non_test_py():
        rel = fp.relative_to(ROOT).as_posix()
        if rel.startswith("persistence/migrations/") or rel.startswith("scripts/"):
            continue
        text = fp.read_text(encoding="utf-8-sig", errors="replace")
        for lineno, line in enumerate(text.splitlines(), 1):
            if "ALTER TABLE" in line or "PRAGMA table_info" in line:
                violations.append((rel, lineno, "ad-hoc schema migration outside persistence/migrations/"))

    # 3. No production file may import retired 9R-C5 compatibility shims
    shim_prefixes = ("core.agent_harness", "core.resources", "core.task_state_store")
    for fp in _iter_first_party_non_test_py():
        rel = fp.relative_to(ROOT).as_posix()
        _, imports = _extract_all_ast_imports(fp, rel)
        for lineno, mod, _sym, _scope, _in_tc in imports:
            if any(mod == s or mod.startswith(s + ".") for s in shim_prefixes):
                violations.append((rel, lineno, f"production code must import canonical target instead of retired shim {mod}"))

    # 4. Unique authoritative class definitions for AgentHarness, BaseTool, TaskStateStore
    harness_defs = []
    basetool_defs = []
    store_defs = []
    for fp in _iter_first_party_non_test_py():
        rel = fp.relative_to(ROOT).as_posix()
        tree = _get_cached_tree(fp, rel)
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                if node.name == "AgentHarness":
                    harness_defs.append(rel)
                elif node.name == "BaseTool":
                    basetool_defs.append(rel)
                elif node.name == "TaskStateStore":
                    store_defs.append(rel)
    assert harness_defs == ["execution/harness.py"], f"Unexpected AgentHarness definitions: {harness_defs}"
    assert basetool_defs == ["execution/tools/base.py"], f"Unexpected BaseTool definitions: {basetool_defs}"
    assert store_defs == ["persistence/task_state_store.py"], f"Unexpected TaskStateStore definitions: {store_defs}"

    assert not violations, f"Phase 9R-C5 boundary violations: {violations}"


def test_dependency_direction_phase9r_c6_boundaries():
    """Enforce Phase 9R-C6 canonical EventBus, projection purity, and transport/persistence separation."""
    violations = []

    # 1. events/ must never import runtime/execution/orchestration/persistence/server/ui/capabilities/core.agent_pool
    forbidden_events_tops = {
        "orchestration", "agents", "execution", "interaction", "memory", "security", "persistence",
        "server", "ui", "capabilities", "workflows", "pipelines", "services",
        "core", "bootstrap",
    }
    for fp in sorted((ROOT / "events").rglob("*.py")):
        rel = fp.relative_to(ROOT).as_posix()
        _, imports = _extract_all_ast_imports(fp, rel)
        for lineno, mod, _sym, _scope, _in_tc in imports:
            top = mod.split(".")[0]
            if top in forbidden_events_tops or mod == "core.agent_pool":
                violations.append((rel, lineno, f"forbidden events import {mod}"))

    # 2. Unique authoritative EventBus class definition
    eventbus_defs = []
    for fp in _iter_first_party_non_test_py():
        rel = fp.relative_to(ROOT).as_posix()
        tree = _get_cached_tree(fp, rel)
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name == "EventBus":
                eventbus_defs.append(rel)
    assert eventbus_defs == ["events/bus.py"], f"Unexpected EventBus definitions: {eventbus_defs}"

    # 3. No production file may import retired 9R-C6 shims or core.agent_pool
    shim_prefixes = ("core.event_bus", "core.events", "core.user_event_stream", "core.agent_pool")
    for fp in _iter_first_party_non_test_py():
        rel = fp.relative_to(ROOT).as_posix()
        _, imports = _extract_all_ast_imports(fp, rel)
        for lineno, mod, _sym, _scope, _in_tc in imports:
            if any(mod == s or mod.startswith(s + ".") for s in shim_prefixes):
                violations.append((rel, lineno, f"production code must import canonical target instead of retired {mod}"))

    # 4. WebSocket transport (server/ws.py) must remain read-only and never write durable task state
    ws_text = (ROOT / "server" / "ws.py").read_text(encoding="utf-8-sig", errors="replace")
    for lineno, line in enumerate(ws_text.splitlines(), 1):
        if ".record_task_event(" in line or ".persist_lifecycle_event(" in line:
            violations.append(("server/ws.py", lineno, "WebSocket transport must not mutate durable TaskStateStore state"))

    assert not violations, f"Phase 9R-C6 boundary violations: {violations}"


def test_dependency_direction_phase9r_c7_boundaries():
    """Enforce Phase 9R-C7 interaction, voice, memory, and provider consolidation boundaries."""
    violations = []

    # 1. memory/ must stay storage/retrieval-focused without importing services, orchestration, agents, or execution
    forbidden_memory_tops = {
        "services", "orchestration", "agents", "execution", "server", "ui", "capabilities", "workflows",
    }
    for fp in sorted((ROOT / "memory").rglob("*.py")):
        rel = fp.relative_to(ROOT).as_posix()
        _, imports = _extract_all_ast_imports(fp, rel)
        for lineno, mod, _sym, _scope, _in_tc in imports:
            top = mod.split(".")[0]
            if top in forbidden_memory_tops:
                violations.append((rel, lineno, f"forbidden memory import {mod}"))

    # 2. providers/ must not import orchestration, workflows, services.assistant_manager, or core.context/vision_manager
    forbidden_provider_prefixes = (
        "orchestration",
        "workflows",
        "services.assistant_manager",
        "core.context",
        "core.vision_manager",
    )
    for fp in sorted((ROOT / "providers").rglob("*.py")):
        rel = fp.relative_to(ROOT).as_posix()
        _, imports = _extract_all_ast_imports(fp, rel)
        for lineno, mod, _sym, _scope, _in_tc in imports:
            if any(mod == p or mod.startswith(p + ".") for p in forbidden_provider_prefixes):
                violations.append((rel, lineno, f"forbidden provider import {mod}"))

    # 3. interaction/voice/tts.py must stay decoupled from WebSocket transport (server.ws)
    tts_fp = ROOT / "interaction" / "voice" / "tts.py"
    if tts_fp.exists():
        _, tts_imports = _extract_all_ast_imports(tts_fp, "interaction/voice/tts.py")
        for lineno, mod, _sym, _scope, _in_tc in tts_imports:
            if mod == "server" or mod.startswith("server."):
                violations.append(("interaction/voice/tts.py", lineno, f"tts.py must not import {mod}"))

    # 4. No production file may import retired 9R-C7 compatibility shims
    shim_prefixes = (
        "core.unified_input_pipeline",
        "core.pending_interaction",
        "core.confirmation_manager",
        "core.conversation_manager",
        "core.context_assembler",
        "core.task_ownership_resolver",
        "core.context",
        "core.session",
        "core.interaction",
        "core.llm_providers",
        "services.voice.conversation_session",
        "services.voice.voice_session_manager",
        "services.voice.events",
        "services.voice.runtime_state",
        "services.voice.speak",
        "services.voice.listen",
        "services.voice.local_conversation_runtime",
        "pipelines.voice",
    )
    for fp in _iter_first_party_non_test_py():
        rel = fp.relative_to(ROOT).as_posix()
        _, imports = _extract_all_ast_imports(fp, rel)
        for lineno, mod, _sym, _scope, _in_tc in imports:
            if any(mod == s or mod.startswith(s + ".") for s in shim_prefixes):
                violations.append((rel, lineno, f"production code must import canonical interaction.* instead of retired {mod}"))

    # 5. Unique authoritative class definitions under interaction/
    expected_defs = {
        "UnifiedInputPipeline": "interaction/input_pipeline.py",
        "SessionManager": "interaction/sessions/manager.py",
        "ContextManager": "interaction/context/manager.py",
        "ContextAssembler": "interaction/context/assembler.py",
        "PendingInteractionManager": "interaction/pending/pending_interaction.py",
        "ConfirmationManager": "interaction/pending/confirmation_manager.py",
        "Layer1IntentRouter": "interaction/routing/layer1_router.py",
        "ConversationSession": "interaction/voice/session.py",
        "TTSRuntime": "interaction/voice/tts.py",
    }
    observed_defs = {cls_name: [] for cls_name in expected_defs}
    for fp in _iter_first_party_non_test_py():
        rel = fp.relative_to(ROOT).as_posix()
        tree = _get_cached_tree(fp, rel)
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name in observed_defs:
                observed_defs[node.name].append(rel)
    for cls_name, expected_rel in expected_defs.items():
        assert observed_defs[cls_name] == [expected_rel], (
            f"Unexpected {cls_name} definitions: {observed_defs[cls_name]}"
        )

    assert not violations, f"Phase 9R-C7 boundary violations: {violations}"


def test_dependency_direction_phase9r_c8_boundaries():
    """Enforce Phase 9R-C8 modular capability boundaries, isolation, and acyclic guarantees."""
    violations = []

    # 1. capabilities/ must never statically import agents, bootstrap, orchestration, server, ui, or services.assistant_manager
    forbidden_cap_tops = {"agents", "bootstrap", "orchestration", "server", "ui"}
    forbidden_cap_prefixes = ("services.assistant_manager", "core.orchestrator", "execution.tools.builtins")
    for fp in sorted((ROOT / "capabilities").rglob("*.py")):
        rel = fp.relative_to(ROOT).as_posix()
        _, imports = _extract_all_ast_imports(fp, rel)
        for lineno, mod, _sym, _scope, _in_tc in imports:
            top = mod.split(".")[0]
            if top in forbidden_cap_tops or any(mod == p or mod.startswith(p + ".") for p in forbidden_cap_prefixes):
                violations.append((rel, lineno, f"forbidden capability import {mod}"))

    # 2. capabilities/terminal/ must remain isolated from generic capabilities/desktop/
    for fp in sorted((ROOT / "capabilities" / "terminal").rglob("*.py")):
        rel = fp.relative_to(ROOT).as_posix()
        _, imports = _extract_all_ast_imports(fp, rel)
        for lineno, mod, _sym, _scope, _in_tc in imports:
            if mod == "capabilities.desktop" or mod.startswith("capabilities.desktop."):
                violations.append((rel, lineno, f"terminal must stay separated from desktop ({mod})"))

    # 3. No production file may import retired 9R-C8 compatibility shims
    shim_prefixes = (
        "execution.adapters",
        "execution.drivers",
        "execution.security.path_sanitizer",
        "execution.tools.builtins",
        "execution.verification.browser",
        "execution.verification.browser_manager",
        "execution.verification.desktop",
        "execution.verification.filesystem",
        "execution.verification.spotify",
        "execution.verification.whatsapp",
        "core.capability_registry",
        "core.workflow_state_machine",
        "orchestration.planning.browser_planner",
        "workflows.browser.workflow",
        "workflows.spotify.workflow",
        "workflows.whatsapp.workflow",
    )
    for fp in _iter_first_party_non_test_py():
        rel = fp.relative_to(ROOT).as_posix()
        _, imports = _extract_all_ast_imports(fp, rel)
        for lineno, mod, _sym, _scope, _in_tc in imports:
            if any(mod == s or mod.startswith(s + ".") for s in shim_prefixes):
                violations.append((rel, lineno, f"production code must import canonical capabilities.* instead of retired {mod}"))

    # 4. Unique authoritative capability & registry class definitions
    expected_defs = {
        "CapabilityRegistry": "capabilities/registry.py",
        "TerminalExecuteTool": "capabilities/terminal/tools.py",
        "WhatsAppSendMessageTool": "capabilities/whatsapp/tools.py",
        "BrowserOpenTool": "capabilities/browser/tools.py",
        "SpotifyPlayTool": "capabilities/spotify/tools.py",
        "FileListTool": "capabilities/filesystem/tools.py",
        "DesktopOpenAppTool": "capabilities/desktop/tools.py",
        "VSCodeOpenWorkspaceTool": "capabilities/vscode/tools.py",
        "AntigravityStatusTool": "capabilities/antigravity/tools.py",
        "WeatherQueryTool": "capabilities/utilities/weather.py",
    }
    observed_defs = {cls_name: [] for cls_name in expected_defs}
    for fp in _iter_first_party_non_test_py():
        rel = fp.relative_to(ROOT).as_posix()
        tree = _get_cached_tree(fp, rel)
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name in observed_defs:
                observed_defs[node.name].append(rel)
    for cls_name, expected_rel in expected_defs.items():
        assert observed_defs[cls_name] == [expected_rel], (
            f"Unexpected {cls_name} definitions: {observed_defs[cls_name]}"
        )

    assert not violations, f"Phase 9R-C8 boundary violations: {violations}"


def test_phase9r_c9_compatibility_shims_and_dormant_modules_retired():
    """All Phase 9R-C9 Class A compatibility shims and Class C dormant paths remain absent."""
    retired_paths = [
        "execution/adapters",
        "execution/drivers",
        "execution/agents",
        "execution/security/path_sanitizer.py",
        "execution/tools/builtins.py",
        "execution/tools/request.py",
        "execution/verification/browser.py",
        "execution/verification/browser_manager.py",
        "execution/verification/desktop.py",
        "execution/verification/filesystem.py",
        "execution/verification/spotify.py",
        "execution/verification/whatsapp.py",
        "core/agent_harness.py",
        "core/agent_pool.py",
        "core/app_intelligence.py",
        "core/capability_registry.py",
        "core/confirmation_manager.py",
        "core/conversation_manager.py",
        "core/conversation_task_router.py",
        "core/context",
        "core/context_assembler.py",
        "core/event_bus.py",
        "core/events.py",
        "core/hardware_inspector.py",
        "core/interaction",
        "core/interfaces",
        "core/llm_providers",
        "core/orchestrator.py",
        "core/pending_interaction.py",
        "core/planner",
        "core/resources",
        "core/scheduler",
        "core/session",
        "core/task_graph",
        "core/task_ownership_resolver.py",
        "core/task_state_store.py",
        "core/unified_input_pipeline.py",
        "core/user_event_stream.py",
        "core/workflow_state_machine.py",
        "interaction/routing/types.py",
        "orchestration/planning/browser_planner.py",
        "pipelines/voice",
        "providers/wakeword/detector.py",
        "services/audio/speech_worker.py",
        "services/greeting_engine.py",
        "services/vision/vision_actions.py",
        "services/voice",
        "workflows/browser",
        "workflows/cross_app",
        "workflows/spotify",
        "workflows/whatsapp",
    ]
    present = [rel for rel in retired_paths if (ROOT / rel).exists()]
    assert not present, f"Retired 9R-C9 shims/dormant modules resurrected: {present}"


def test_dependency_direction_perception_boundaries():
    """Phase P0-B: perception/ stays shared read-only infrastructure without importing agents/orchestration/execution/capabilities."""
    violations = []
    perc_dir = ROOT / "perception"
    if perc_dir.exists():
        forbidden_perc_tops = {
            "agents", "bootstrap", "capabilities", "execution",
            "orchestration", "providers", "server", "ui", "workflows", "pipelines",
        }
        for fp in sorted(perc_dir.rglob("*.py")):
            rel = fp.relative_to(ROOT).as_posix()
            _, imports = _extract_all_ast_imports(fp, rel)
            for lineno, mod, _sym, _scope, _in_tc in imports:
                top = mod.split(".")[0]
                if top in forbidden_perc_tops or mod in ("core.vision_manager", "core.desktop_context_manager"):
                    violations.append((rel, lineno, f"forbidden perception import {mod}"))
    assert not violations, f"Phase P0-B perception boundary violations: {violations}"
