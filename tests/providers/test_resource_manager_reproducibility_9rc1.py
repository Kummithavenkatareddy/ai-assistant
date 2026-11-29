"""Phase 9R-C1 tests verifying providers.resource_manager reproducibility without models/."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from providers.llm.pydantic_ai_adapter import SamGatewayModel
from providers.resource_manager.interfaces import IModelResourceManager
from providers.resource_manager.manager import ModelResourceManager
from providers.resource_manager.policies import ModelConcurrencyPolicy, ModelResourcePolicyConfig
from providers.resource_manager.providers import MockModelProvider
from providers.resource_manager.requests import ModelPriority, ModelRequest, ModelRole


def test_providers_resource_manager_arbitration_and_gateway_import():
    """SamGatewayModel and ModelResourceManager operate cleanly via providers.resource_manager."""
    policy = ModelResourcePolicyConfig(
        policies={
            ModelRole.FAST_LOCAL: ModelConcurrencyPolicy(model_role=ModelRole.FAST_LOCAL, max_concurrent_leases=1),
            ModelRole.CLOUD: ModelConcurrencyPolicy(model_role=ModelRole.CLOUD, max_concurrent_leases=1),
        }
    )
    mgr = ModelResourceManager(config=policy)
    assert isinstance(mgr, IModelResourceManager)
    mock_prov = MockModelProvider(model_role=ModelRole.FAST_LOCAL, default_response="Mock OK")
    mgr.register_provider(ModelRole.FAST_LOCAL, mock_prov)

    gw = SamGatewayModel(model_manager=mgr)
    assert gw.model_manager is mgr

    req = ModelRequest(model_role=ModelRole.FAST_LOCAL, prompt="Hello SAM", priority=ModelPriority.USER_ACTION)
    lease = mgr.acquire_lease(req, timeout=2.0)
    assert lease is not None
    mgr.release_lease(lease)

    res = mgr.execute_request(ModelRequest(model_role=ModelRole.FAST_LOCAL, prompt="Hello SAM 2", priority=ModelPriority.USER_ACTION))
    assert res.success is True
    assert res.output == "Mock OK"


def test_clean_clone_without_models_dir_imports_all_consumers(tmp_path):
    """Fresh subprocess snapshot excluding models/ imports providers.resource_manager and consumers cleanly."""
    repo_root = Path(__file__).resolve().parents[2]
    snapshot = tmp_path / "clean_clone"
    snapshot.mkdir()

    for rel in (
        "agents",
        "bootstrap",
        "orchestration",
        "workflows",
        "providers",
        "core",
        "contracts",
        "events",
        "interaction",
        "security",
        "persistence",
        "execution",
        "capabilities",
        "memory",
        "config",
        "logs",
        "services",
    ):
        src = repo_root / rel
        if src.exists():
            shutil.copytree(
                src,
                snapshot / rel,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "scratch"),
            )

    assert not (snapshot / "models").exists()

    code = (
        "import providers.resource_manager, "
        "providers.llm.pydantic_ai_adapter, "
        "orchestration.planning.planner, "
        "orchestration.scheduling.scheduler, "
        "execution.harness; "
        "from providers.resource_manager import ModelResourceManager, ModelRole; "
        "print(ModelRole.FAST_LOCAL.value)"
    )
    env = {
        "SYSTEMROOT": "C:\\Windows",
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
        "USERPROFILE": str(tmp_path),
        "HOME": str(tmp_path),
        "TESTING": "1",
        "SAM_DATA_DIR": str(tmp_path / "data"),
    }
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(snapshot),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"Clean clone import failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
    assert "fast_local" in proc.stdout.lower()
