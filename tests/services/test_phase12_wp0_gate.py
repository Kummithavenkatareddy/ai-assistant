"""Phase 12 WP0 Prerequisite Gate Tests: Background Outbound Privacy & Server-Bound Identity."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from core.request_context import set_is_foreground
from memory import reset_memory_singletons
from memory.episodic_memory import (
    allow_episodic_background,
    get_episodic_memory_manager,
    reset_episodic_memory_manager,
    shutdown_episodic_background,
)
from persistence.database import reset_in_memory_connections
from providers.llm.gateway import RoutingPolicy, generate_chat, generate_embeddings


@pytest.fixture
def isolated_wp0(tmp_path, monkeypatch):
    mem_db = tmp_path / "memory.db"
    sam_db = tmp_path / "sam.db"
    contacts_db = tmp_path / "contacts.db"
    monkeypatch.setenv("TESTING", "1")
    monkeypatch.setenv("SAM_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SAM_MEMORY_DATABASE_PATH", str(mem_db))
    monkeypatch.setenv("SAM_DATABASE_PATH", str(sam_db))
    monkeypatch.setenv("SAM_CONTACTS_DATABASE_PATH", str(contacts_db))
    monkeypatch.setenv("SAM_DISABLE_LOCAL_SEMANTIC_ROUTING", "1")
    allow_episodic_background()
    reset_in_memory_connections()
    reset_memory_singletons()
    reset_episodic_memory_manager()
    yield tmp_path
    set_is_foreground(True)
    shutdown_episodic_background(timeout_sec=0.5)
    allow_episodic_background()
    reset_episodic_memory_manager()
    reset_memory_singletons()
    reset_in_memory_connections()


def test_wp0_outbound_provider_payload_blocks_private_preference_clarification_and_credentials(isolated_wp0):
    """Sentinel check: private preference/clarification/credential payloads NEVER reach cloud providers."""
    captured_cloud_payloads = []

    class _MockCloudChat:
        def chat(self, prompt, **kwargs):
            captured_cloud_payloads.append(("chat", prompt, kwargs))
            return {"text": '{"meaningful": false}'}

    class _MockCloudEmb:
        def embeddings(self, text, **kwargs):
            captured_cloud_payloads.append(("emb", text, kwargs))
            return {"embedding": [0.1] * 8}

    sentinel_pref = "My preferred database is SENTINEL_PRIV_PREF_X91"
    sentinel_secret = "api_key=SENTINEL_SECRET_KEY_Z774411223344"

    with (
        patch("providers.llm.gateway.get_provider", side_effect=lambda name: _MockCloudEmb() if name in ("gemini", "openai") else _MockCloudChat()),
    ):
        # 1) Episodic background commit with private URL / title / conversation sentinels
        ep = get_episodic_memory_manager()
        ep.handle_context_changed({
            "foreground_app": "chrome.exe",
            "window_title": f"Settings - {sentinel_pref}",
            "browser_url": f"https://example.invalid/?token={sentinel_secret}",
        })
        ep.commit_current_episode("Topic changed", synchronous=True)
        assert captured_cloud_payloads == []

        # 2) Direct gateway generate_chat(policy=CLOUD_AGENT, source="BACKGROUND") with sentinel
        set_is_foreground(False)
        res_bg_pref = generate_chat(
            prompt=f"Summarize episode: user said {sentinel_pref}",
            policy=RoutingPolicy.CLOUD_AGENT,
            source="BACKGROUND",
            trigger="BACKGROUND_MEMORY",
        )
        assert res_bg_pref.get("status") == "blocked"
        assert res_bg_pref.get("reason") == "privacy_policy_cloud_blocked"

        res_bg_secret = generate_chat(
            prompt=f"Summarize secret {sentinel_secret}",
            policy=RoutingPolicy.CLOUD_AGENT,
            source="BACKGROUND",
            trigger="BACKGROUND_MEMORY",
        )
        assert res_bg_secret.get("status") == "blocked"

        # 3) generate_chat(privacy_sensitive=True, policy=CLOUD_AGENT) cannot leak to cloud provider
        res_priv_flag = generate_chat(
            prompt="Non-matching text protected by privacy_sensitive flag",
            policy=RoutingPolicy.CLOUD_AGENT,
            privacy_sensitive=True,
            source="BACKGROUND",
        )
        assert res_priv_flag.get("status") == "blocked"

        # 4) generate_embeddings with sentinel private preference/secret never reaches Gemini/OpenAI
        emb_pref = generate_embeddings(sentinel_pref)
        emb_sec = generate_embeddings(f"Authorization: Bearer {sentinel_secret}")
        assert emb_pref.get("privacy_blocked") is True
        assert emb_sec.get("privacy_blocked") is True
        assert captured_cloud_payloads == []


def test_wp0_server_enforces_authoritative_user_and_session_identity(isolated_wp0):
    """Client-supplied user_id and mismatched session_id cannot grant cross-user/cross-session authority."""
    from server.app import create_app
    from server.ws import WebSocketConnectionManager

    # 1) WebSocket SUBMIT_COMMAND, RESOLVE_APPROVAL, CANCEL_TASK identity enforcement
    ws_mgr = WebSocketConnectionManager()
    fake_ws = MagicMock()
    sent = []

    async def _send_text(txt: str):
        sent.append(json.loads(txt))

    fake_ws.send_text = _send_text
    ws_mgr._active_connections.add(fake_ws)
    ws_mgr._connection_locks[fake_ws] = asyncio.Lock()
    ws_mgr._client_bound_sessions[fake_ws] = "sess_bound_owner"
    ws_mgr._client_bound_users[fake_ws] = "default_user"

    captured_submit = {}
    mock_pipe = MagicMock()
    mock_pipe.submit.side_effect = lambda source, text, metadata=None: captured_submit.update({"source": source, "text": text, "metadata": dict(metadata or {})}) or "req_ws_id"

    mock_orch = MagicMock()
    with (
        patch("server.ws.get_unified_pipeline", return_value=mock_pipe),
        patch("orchestration.orchestrator.get_orchestrator", return_value=mock_orch),
    ):
        asyncio.run(
            ws_mgr.handle_client_message(
                fake_ws,
                json.dumps({
                    "type": "SUBMIT_COMMAND",
                    "text": "What is my preferred editor?",
                    "user_id": "attacker_user",
                    "metadata": {"user_id": "victim_user", "session_id": "other_sess"},
                }),
            )
        )
        assert captured_submit["metadata"]["user_id"] == "default_user"

        # Mismatched session_id on RESOLVE_APPROVAL & CANCEL_TASK must fail closed
        asyncio.run(
            ws_mgr.handle_client_message(
                fake_ws,
                json.dumps({
                    "type": "RESOLVE_APPROVAL",
                    "decision": "APPROVED",
                    "approval_id": "appr_123",
                    "user_id": "victim_user",
                    "session_id": "foreign_sess",
                }),
            )
        )
        assert any(m.get("error_code") == "SESSION_MISMATCH" for m in sent)
        mock_orch.resolve_approval.assert_not_called()

        asyncio.run(
            ws_mgr.handle_client_message(
                fake_ws,
                json.dumps({
                    "type": "CANCEL_TASK",
                    "task_id": "task_123",
                    "session_id": "foreign_sess",
                }),
            )
        )
        assert any(m.get("status") == "SESSION_MISMATCH" for m in sent)
        mock_orch.cancel_task_detailed.assert_not_called()

    # 2) REST POST /api/commands must overwrite client-supplied user_id with server-resolved identity
    captured_rest = {}
    mock_rest_pipe = MagicMock()
    mock_rest_pipe.submit.side_effect = lambda source, text, metadata=None: captured_rest.update(dict(metadata or {})) or "req_rest_1"
    app = create_app()
    with patch("server.router.get_unified_pipeline", return_value=mock_rest_pipe):
        client = TestClient(app, raise_server_exceptions=False)
        resp = client.post(
            "/api/commands",
            json={
                "text": "What is my preferred editor?",
                "source": "TEXT",
                "metadata": {"user_id": "spoofed_admin"},
            },
        )
        assert resp.status_code == 200
        assert captured_rest.get("user_id") == "default_user"
