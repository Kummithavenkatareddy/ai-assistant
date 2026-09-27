"""
Architecture verification tests.
Protects the codebase against reintroducing legacy root packages, upward imports,
or ambiguous subsystem boundaries.
"""

import os
import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent

DELETED_LEGACY_PACKAGES = [
    "actions", "brain", "ai", "assistant", "task_context",
    "browser", "whatsapp", "vision", "wakeword", "voice_runtime", "speech", "agents"
]

CANONICAL_PROD_DIRS = [
    "contracts", "core", "orchestration", "workflows", "capabilities",
    "execution", "services", "pipelines", "providers", "memory",
    "database", "models", "security", "infrastructure", "config", "ui", "tools"
]


def test_no_legacy_root_packages_exist():
    """Verify that none of the deleted legacy root packages exist as directories."""
    for pkg in DELETED_LEGACY_PACKAGES:
        pkg_path = ROOT / pkg
        assert not pkg_path.exists(), f"Legacy root package '{pkg}' must not exist!"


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


def test_dependency_direction_contracts_are_runtime_neutral():
    """Contracts must not import runtime layers at top-level execution."""
    contracts_dir = ROOT / "contracts"
    if not contracts_dir.exists():
        return
        
    violations = []
    for root, _, files in os.walk(contracts_dir):
        for file in files:
            if file.endswith(".py"):
                fp = Path(root) / file
                try:
                    with open(fp, "r", encoding="utf-8") as f:
                        tree = ast.parse(f.read(), filename=str(fp))
                    for node in tree.body:
                        # Top-level statements only (not inside if TYPE_CHECKING:)
                        if isinstance(node, ast.Import):
                            for alias in node.names:
                                if alias.name.split('.')[0] in ["orchestration", "workflows", "execution", "services", "pipelines", "providers", "core", "ui"]:
                                    violations.append((str(fp.relative_to(ROOT)), node.lineno, alias.name))
                        elif isinstance(node, ast.ImportFrom):
                            if node.module and node.module.split('.')[0] in ["orchestration", "workflows", "execution", "services", "pipelines", "providers", "core", "ui"]:
                                violations.append((str(fp.relative_to(ROOT)), node.lineno, node.module))
                except Exception as e:
                    violations.append((str(fp.relative_to(ROOT)), 0, str(e)))
                    
    assert not violations, f"Contracts must be runtime-neutral: {violations}"
