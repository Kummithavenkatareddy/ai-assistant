"""
Test suite for newly integrated authoritative REST endpoints:
- GET /api/agents
- GET /api/files/permissions
- GET /api/settings
- POST /api/settings
- AUDIO_LEVEL telemetry
"""

import pytest
from fastapi.testclient import TestClient
from server.app import create_app
from server.auth import get_session_token, set_session_token


@pytest.fixture
def client():
    set_session_token("test-token-12345")
    app = create_app()
    return TestClient(app)


@pytest.fixture
def auth_headers():
    return {"X-Session-Token": "test-token-12345"}


def test_get_agents_telemetry(client, auth_headers):
    """GET /api/agents returns authoritative roles and worker pool structure."""
    res = client.get("/api/agents", headers=auth_headers)
    assert res.status_code == 200
    data = res.json()
    assert "system_roles" in data
    assert "actual_agent_pool" in data
    assert "max_active_agents" in data

    roles = [r["role"] for r in data["system_roles"]]
    assert "Coordinator" in roles
    assert "Planner" in roles
    assert "Executor" in roles
    assert "Verifier" in roles


def test_get_files_permissions(client, auth_headers):
    """GET /api/files/permissions returns project root, sandbox status, and grants."""
    res = client.get("/api/files/permissions", headers=auth_headers)
    assert res.status_code == 200
    data = res.json()
    assert "project_root" in data
    assert data["path_sanitizer_enabled"] is True
    assert "protected_paths" in data
    assert "active_grants" in data
    assert isinstance(data["recent_audit_records"], list)


def test_get_and_update_settings(client, auth_headers):
    """GET and POST /api/settings reads and updates valid runtime settings."""
    # 1. Read settings
    res = client.get("/api/settings", headers=auth_headers)
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "ok"
    assert "settings" in data
    orig_voice = data["settings"].get("voice_provider")

    # 2. Update a valid safe setting
    up_res = client.post(
        "/api/settings",
        json={"conversation_timeout": 12.0},
        headers=auth_headers,
    )
    assert up_res.status_code == 200
    up_data = up_res.json()
    assert up_data["status"] == "ok"
    assert up_data["settings"]["conversation_timeout"] == 12.0
