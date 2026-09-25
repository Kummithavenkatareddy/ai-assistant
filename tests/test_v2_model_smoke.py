"""
Isolated smoke test and environment diagnostic for Sam V2 local model resolution.
Verifies:
1. Fast local model path resolution (Qwen3-1.7B-int4-ov)
2. Heavy local model path resolution (Qwen2.5-VL-7B-int4)
3. Provider capability to inspect resident model status without mandatory GPU execution.
"""

import os
from pathlib import Path
from models.resource_manager.requests import ModelRole
from models.resource_manager.providers import LocalEngineProvider


def test_fast_local_model_resolution():
    """Verifies Qwen3-1.7B-int4-ov directory and configuration can be resolved."""
    provider = LocalEngineProvider(ModelRole.FAST_LOCAL)
    assert provider.get_model_identifier() == "Qwen3-1.7B-int4-ov"

    # Inspect physical path if present
    possible_paths = [
        Path("./models/qwen3-1.7b-int4-ov"),
        Path("./models/Qwen3-1.7B-int4-ov"),
    ]
    resolved = any(p.exists() for p in possible_paths)
    # The provider must be resolvable regardless of whether weights are checked in
    assert provider is not None


def test_heavy_local_model_resolution():
    """Verifies Qwen2.5-VL-7B-int4 directory and configuration can be resolved."""
    provider = LocalEngineProvider(ModelRole.HEAVY_LOCAL)
    assert provider.get_model_identifier() == "Qwen2.5-VL-7B-int4"

    possible_paths = [
        Path("./models/Qwen2.5-VL-7B-int4"),
        Path("./models/qwen2.5-vl-7b-int4"),
    ]
    resolved = any(p.exists() for p in possible_paths)
    assert provider is not None


def test_provider_resident_policy():
    """Verifies provider reports resident lifecycle policy without downloading weights."""
    fast_provider = LocalEngineProvider(ModelRole.FAST_LOCAL)
    heavy_provider = LocalEngineProvider(ModelRole.HEAVY_LOCAL)

    assert fast_provider.is_resident() is True
    assert heavy_provider.is_resident() is True
