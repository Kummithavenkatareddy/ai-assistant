"""
Canonical test fixtures for the ai-assistant test suite.
Provides isolated database instances, mock LLM providers, and environment isolation.
"""

import os
import sys
import tempfile
import pytest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Ensure workspace root is always in sys.path
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def isolate_env(monkeypatch):
    """Isolate environment variables for deterministic test runs."""
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-openrouter-key")
    monkeypatch.setenv("LOCAL_LLM_HOST", "127.0.0.1")
    monkeypatch.setenv("LOCAL_LLM_PORT", "8000")
    monkeypatch.setenv("SARVAM_API_KEY", "test-sarvam-key")
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "test-spotify-id")
    monkeypatch.setenv("SPOTIFY_CLIENT_SECRET", "test-spotify-secret")


@pytest.fixture
def temp_db(tmp_path):
    """Provides an isolated SQLite database path for testing memory and contacts."""
    db_path = str(tmp_path / "test_memory.db")
    return db_path


@pytest.fixture
def mock_speech():
    """Mock speech service for voice feedback assertions."""
    mock = MagicMock()
    mock.speak = MagicMock()
    mock.stop = MagicMock()
    return mock
