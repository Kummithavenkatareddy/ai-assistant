"""
Tests for ConfigManager and Configuration Architecture.

Validates:
1. config/settings.json, config/models_config.json, and config/config_schema.json loading.
2. Voice provider selection: LOCAL / SARVAM.
3. LLM provider selection: OPENROUTER / GEMINI / LOCAL.
4. Fallback order retrieval and updates.
5. Model selection per provider and available models list.
6. Wake-word configuration (phrase, threshold, response text, toggle).
7. Conversation timeout retrieval and updates.
8. Safe runtime settings bulk retrieval and updates.
9. Validation against schema/rules with rejection of invalid inputs.
10. settings.py resolution functions.
"""

import json
import os
import shutil
import tempfile
import pytest

from services.config_manager import ConfigManager, get_config_manager
from config.settings import get_voice_provider, get_llm_provider, get_llm_mode


@pytest.fixture
def temp_config_dir():
    """Creates a temporary config directory populated with standard files."""
    tmp = tempfile.mkdtemp(prefix="sam_config_test_")
    src_dir = os.path.abspath("config")

    for fname in ["settings.json", "models_config.json", "config_schema.json", "apps.json"]:
        src_path = os.path.join(src_dir, fname)
        dst_path = os.path.join(tmp, fname)
        if os.path.exists(src_path):
            shutil.copy2(src_path, dst_path)
    yield tmp
    shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture(autouse=True)
def isolate_env():
    """Isolates environment variables across tests."""
    orig = os.environ.copy()
    yield
    os.environ.clear()
    os.environ.update(orig)


def test_01_config_manager_loads_all_files(temp_config_dir):
    """Verifies that ConfigManager loads settings, models_config, and schema."""
    mgr = ConfigManager(config_dir=temp_config_dir)
    assert mgr.settings is not None
    assert "voice" in mgr.settings
    assert "llm" in mgr.settings
    assert "wake_words" in mgr.settings

    assert mgr.models_config is not None
    assert "providers" in mgr.models_config
    assert "LOCAL" in mgr.models_config["providers"]
    assert "OPENROUTER" in mgr.models_config["providers"]
    assert "GEMINI" in mgr.models_config["providers"]
    assert "SARVAM" in mgr.models_config["providers"]

    assert mgr.schema is not None
    assert "properties" in mgr.schema


def test_02_voice_provider_get_and_set(temp_config_dir):
    """Verifies reading/writing LOCAL and SARVAM voice provider."""
    mgr = ConfigManager(config_dir=temp_config_dir)

    # Set to SARVAM
    ok = mgr.set_voice_provider("SARVAM")
    assert ok is True
    assert mgr.get_voice_provider() == "SARVAM"

    # Verify persisted to disk
    with open(os.path.join(temp_config_dir, "settings.json"), "r") as f:
        disk_cfg = json.load(f)
    assert disk_cfg["voice"]["provider"] == "SARVAM"

    # Set to LOCAL
    ok = mgr.set_voice_provider("LOCAL")
    assert ok is True
    assert mgr.get_voice_provider() == "LOCAL"

    # Reject invalid provider
    ok = mgr.set_voice_provider("INVALID_PROVIDER")
    assert ok is False
    assert mgr.get_voice_provider() == "LOCAL"


def test_03_llm_provider_get_and_set(temp_config_dir):
    """Verifies reading/writing OPENROUTER, GEMINI, and LOCAL LLM providers."""
    mgr = ConfigManager(config_dir=temp_config_dir)

    # 1. OPENROUTER
    ok = mgr.set_llm_provider("OPENROUTER")
    assert ok is True
    assert mgr.get_llm_provider() == "OPENROUTER"

    # 2. GEMINI
    ok = mgr.set_llm_provider("GEMINI")
    assert ok is True
    assert mgr.get_llm_provider() == "GEMINI"

    # 3. LOCAL
    ok = mgr.set_llm_provider("LOCAL")
    assert ok is True
    assert mgr.get_llm_provider() == "LOCAL"

    # Reject invalid provider
    ok = mgr.set_llm_provider("UNSUPPORTED_LLM")
    assert ok is False
    assert mgr.get_llm_provider() == "LOCAL"


def test_04_fallback_order_get_and_set(temp_config_dir):
    """Verifies fallback order retrieval and persistence."""
    mgr = ConfigManager(config_dir=temp_config_dir)

    order = mgr.get_fallback_order()
    assert isinstance(order, list)

    new_order = ["GEMINI", "OPENROUTER"]
    ok = mgr.set_fallback_order(new_order)
    assert ok is True
    assert mgr.get_fallback_order() == new_order

    # Filter invalid entries
    mgr.set_fallback_order(["GEMINI", "BOGUS", "LOCAL"])
    assert mgr.get_fallback_order() == ["GEMINI", "LOCAL"]


def test_05_model_selection_and_available_models(temp_config_dir):
    """Verifies querying available models and setting active model."""
    mgr = ConfigManager(config_dir=temp_config_dir)

    # Check available models per provider
    local_models = mgr.get_available_models("LOCAL")
    assert "Qwen3-1.7B-int4-ov" in local_models

    openrouter_models = mgr.get_available_models("OPENROUTER")
    assert len(openrouter_models) > 0

    gemini_models = mgr.get_available_models("GEMINI")
    assert "gemini-2.5-flash" in gemini_models

    sarvam_models = mgr.get_available_models("SARVAM")
    assert "saaras:v1" in sarvam_models

    # Update selected model
    ok = mgr.set_selected_model("deepseek/deepseek-r1:free")
    assert ok is True
    assert mgr.get_selected_model() == "deepseek/deepseek-r1:free"


def test_06_wake_word_settings(temp_config_dir):
    """Verifies wake phrase, sensitivity threshold, and response phrase."""
    mgr = ConfigManager(config_dir=temp_config_dir)

    ok = mgr.set_wakeword_settings(
        phrase="hey sam",
        threshold=0.55,
        response_text="Ready!",
        response_enabled=True
    )
    assert ok is True

    ww = mgr.get_wakeword_settings()
    assert ww["phrase"] == "hey sam"
    assert ww["wake_threshold"] == 0.55
    assert ww["wake_response_text"] == "Ready!"
    assert ww["wake_response_enabled"] is True

    # Reject out of bounds threshold
    invalid = mgr.set_wakeword_settings(threshold=1.5)
    assert invalid is False
    assert mgr.get_wakeword_settings()["wake_threshold"] == 0.55


def test_07_conversation_timeout(temp_config_dir):
    """Verifies reading/writing conversation mode timeout."""
    mgr = ConfigManager(config_dir=temp_config_dir)

    ok = mgr.set_conversation_timeout(12.5)
    assert ok is True
    assert mgr.get_conversation_timeout() == 12.5

    # Reject non-positive timeout
    assert mgr.set_conversation_timeout(-5.0) is False
    assert mgr.set_conversation_timeout(0.0) is False
    assert mgr.get_conversation_timeout() == 12.5


def test_08_safe_runtime_settings_bulk_update(temp_config_dir):
    """Verifies bulk snapshot and safe runtime setting updates."""
    mgr = ConfigManager(config_dir=temp_config_dir)

    snapshot = mgr.get_safe_runtime_settings()
    assert "voice_provider" in snapshot
    assert "llm_provider" in snapshot
    assert "conversation_timeout" in snapshot

    updates = {
        "voice_provider": "SARVAM",
        "llm_provider": "GEMINI",
        "conversation_timeout": 15.0,
        "wake_threshold": 0.60,
        "tts_speed": 1.1,
    }
    is_valid, errors = mgr.update_safe_runtime_settings(updates)
    assert is_valid is True
    assert len(errors) == 0

    assert mgr.get_voice_provider() == "SARVAM"
    assert mgr.get_llm_provider() == "GEMINI"
    assert mgr.get_conversation_timeout() == 15.0
    assert mgr.get_wakeword_settings()["wake_threshold"] == 0.60
    assert mgr.settings["tts"]["speed"] == 1.1


def test_09_schema_validation(temp_config_dir):
    """Verifies validation logic flags invalid settings and accepts valid ones."""
    mgr = ConfigManager(config_dir=temp_config_dir)

    # Valid config
    valid, errors = mgr.validate_settings()
    assert valid is True
    assert len(errors) == 0

    # Invalid config: bad voice provider and negative timeout
    bad_cfg = {
        "voice": {"provider": "NON_EXISTENT"},
        "llm": {"provider": "BAD_LLM", "fallback_order": "not_a_list"},
        "wake_words": {"wake_threshold": 5.0, "conversation_mode_timeout": -10.0}
    }
    valid, errors = mgr.validate_settings(bad_cfg)
    assert valid is False
    assert len(errors) >= 4


def test_10_settings_resolution_alignment(temp_config_dir, monkeypatch):
    """Verifies config/settings.py helper functions resolve provider cleanly."""
    monkeypatch.setenv("SAM_VOICE_PROVIDER", "SARVAM")
    monkeypatch.setenv("SAM_LLM_PROVIDER", "OPENROUTER")

    assert get_voice_provider() == "SARVAM"
    assert get_llm_provider() == "OPENROUTER"
    assert get_llm_mode() == "CLOUD"

    monkeypatch.setenv("SAM_VOICE_PROVIDER", "LOCAL")
    monkeypatch.setenv("SAM_LLM_PROVIDER", "LOCAL")

    assert get_voice_provider() == "LOCAL"
    assert get_llm_provider() == "LOCAL"
    assert get_llm_mode() == "LOCAL"
