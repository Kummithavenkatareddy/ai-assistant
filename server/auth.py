"""
Authentication Guard for SAM Desktop Server.
Provides ephemeral session token validation for loopback desktop IPC.
"""

import os
from typing import Optional
from fastapi import HTTPException, Security, Request, status
from fastapi.security import APIKeyHeader, HTTPBearer, HTTPAuthorizationCredentials
from logs.logger import logger

_session_token: Optional[str] = os.getenv("SAM_AUTH_TOKEN")
api_key_header = APIKeyHeader(name="X-Session-Token", auto_error=False)
bearer_scheme = HTTPBearer(auto_error=False)


def set_session_token(token: Optional[str]) -> None:
    """Sets the server-wide session token for the current process lifetime."""
    global _session_token
    _session_token = token
    if token:
        logger.info("[AUTH] Desktop session token configured.")
    else:
        logger.info("[AUTH] Desktop session token cleared (loopback-only mode).")


def get_session_token() -> Optional[str]:
    """Returns the currently active session token."""
    return _session_token


def resolve_server_user_id(token: Optional[str] = None) -> str:
    """Returns the authoritative server-established user identity for desktop IPC.

    Client-supplied payload ``user_id`` fields must never grant cross-user
    authority over memories, pending interactions, or tasks.
    """
    env_uid = (os.getenv("SAM_SERVER_USER_ID") or "").strip()
    return env_uid or "default_user"


def verify_token(
    request: Request,
    api_key: Optional[str] = Security(api_key_header),
    credentials: Optional[HTTPAuthorizationCredentials] = Security(bearer_scheme),
) -> bool:
    """
    Validates that incoming HTTP request is authenticated with the active session token.
    If no token is set (dev mode), requests are restricted to loopback (127.0.0.1).
    """
    client_host = request.client.host if request.client else "unknown"
    
    # Always require loopback interface (or testclient in test runners)
    if client_host not in ("127.0.0.1", "localhost", "::1", "testclient"):
        logger.warning(f"[AUTH] Non-loopback access rejected from {client_host}")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: SAM Desktop API only permits local loopback access."
        )

    # If a session token is configured, enforce matching token
    if _session_token:
        supplied_token = api_key or (credentials.credentials if credentials else None)
        # Also check query param if not in header
        if not supplied_token:
            supplied_token = request.query_params.get("token")

        if not supplied_token or supplied_token != _session_token:
            reason = "missing_token" if not supplied_token else "token_mismatch"
            logger.warning(
                f"[AUTH] Invalid or missing session token from {client_host} "
                f"route={request.url.path} reason={reason}"
            )
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: Invalid or missing session token."
            )

    return True


def verify_ws_token(token: Optional[str], client_host: str) -> bool:
    """Validates session token for WebSocket handshakes."""
    if client_host not in ("127.0.0.1", "localhost", "::1", "testclient"):
        logger.warning(f"[AUTH] Non-loopback WebSocket rejected from {client_host}")
        return False

    if _session_token:
        if not token or token != _session_token:
            reason = "missing_token" if not token else "token_mismatch"
            logger.warning(
                f"[AUTH] Invalid WebSocket session token from {client_host} reason={reason}"
            )
            return False

    return True
