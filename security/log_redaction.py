"""
Conservative secret redaction helpers for diagnostic logging.

Redacts structured secret fields (API keys, session tokens, passwords,
Authorization headers, execution capabilities, signatures) and recognized
token formats before diagnostic emission. Free-form natural language that
embeds an unmarked secret without key/header/prefix structure cannot always
be statically identified, so diagnostic content logging stays opt-in and
conservatively redacted/bounded.
"""

from __future__ import annotations

import os
import re
from typing import Any, FrozenSet


SENSITIVE_FIELD_NAMES: FrozenSet[str] = frozenset({
    "api_key",
    "apikey",
    "x_api_key",
    "x-api-key",
    "token",
    "session_token",
    "x_session_token",
    "x-session-token",
    "auth_token",
    "sam_auth_token",
    "access_token",
    "refresh_token",
    "id_token",
    "bearer_token",
    "password",
    "passwd",
    "pwd",
    "secret",
    "client_secret",
    "master_secret",
    "authorization",
    "auth_header",
    "cookie",
    "set_cookie",
    "set-cookie",
    "capability",
    "_capability",
    "execution_capability",
    "signature",
    "private_key",
    "credential",
    "credentials",
})

_SENSITIVE_KEY_SUFFIXES = (
    "_api_key",
    "_apikey",
    "_token",
    "_secret",
    "_password",
    "_passwd",
    "_capability",
    "_signature",
    "_credential",
    "_credentials",
)

_HEADER_PATTERNS = (
    re.compile(r"(?i)(Authorization\s*:\s*(?:Bearer|Basic|Token|Digest)\s+)([^\s,;\"']+)"),
    re.compile(r"(?i)((?:X-Session-Token|X-API-Key|X-Auth-Token)\s*[:=]\s*)([^\s,;\"']+)"),
    re.compile(r"(?i)(\bBearer\s+)([A-Za-z0-9._\-+/=]{8,})"),
)

_KV_JSON_PATTERN = re.compile(
    r"""(?ix)
    (["']?(?:api[_-]?key|apikey|session[_-]?token|auth[_-]?token|sam_auth_token|
            access[_-]?token|refresh[_-]?token|id[_-]?token|bearer[_-]?token|
            password|passwd|pwd|client[_-]?secret|master[_-]?secret|secret|
            authorization|x[_-]?session[_-]?token|x[_-]?api[_-]?key|
            execution[_-]?capability|capability|signature|private[_-]?key|
            token)["']?\s*[:=]\s*)
    ("[^"]*"|'[^']*'|[^\s,;}\]]+)
    """
)

_TOKEN_PREFIX_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bAIza[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{10,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bcap-[0-9a-fA-F]{16,}\b"),
)


def is_sensitive_field_name(name: Any) -> bool:
    norm = str(name or "").strip().lower()
    if not norm:
        return False
    norm_underscore = norm.replace("-", "_")
    if norm in SENSITIVE_FIELD_NAMES or norm_underscore in SENSITIVE_FIELD_NAMES:
        return True
    return any(norm_underscore.endswith(suffix) for suffix in _SENSITIVE_KEY_SUFFIXES)


def redact_secret_text(text: str, max_len: int = 240) -> str:
    """Redacts headers, structured secret pairs, and recognized token formats."""
    if not text:
        return ""
    sanitized = str(text)
    for pat in _HEADER_PATTERNS:
        sanitized = pat.sub(r"\1[REDACTED]", sanitized)
    sanitized = _KV_JSON_PATTERN.sub(r"\1[REDACTED]", sanitized)
    for pat in _TOKEN_PREFIX_PATTERNS:
        sanitized = pat.sub("[REDACTED]", sanitized)
    if max_len > 0 and len(sanitized) > max_len:
        sanitized = sanitized[:max_len] + "...[TRUNCATED]"
    return sanitized


def redact_structured_data(data: Any, max_depth: int = 8) -> Any:
    """Recursively redacts sensitive fields from mappings and sequences for logging."""
    if max_depth <= 0:
        return "[REDACTED_DEPTH_LIMIT]"
    if isinstance(data, dict):
        redacted = {}
        for k, v in data.items():
            if is_sensitive_field_name(k):
                redacted[k] = "[REDACTED]"
            else:
                redacted[k] = redact_structured_data(v, max_depth=max_depth - 1)
        return redacted
    if isinstance(data, (list, tuple)):
        items = [redact_structured_data(item, max_depth=max_depth - 1) for item in data]
        return tuple(items) if isinstance(data, tuple) else items
    if isinstance(data, str):
        return redact_secret_text(data)
    return data


_SENSITIVE_KEY_ENV_VARS = (
    "OPENROUTER_API_KEY",
    "GEMINI_API_KEY",
    "OPENAI_API_KEY",
    "XAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "DEEPSEEK_API_KEY",
)

_SENSITIVE_PROMPT_PATTERNS = (
    re.compile(r"(?i)(bearer\s+)[a-zA-Z0-9_\-\.]{16,}"),
    re.compile(r"(?i)(api[_-]?key\s*[:=]\s*['\"]?)[a-zA-Z0-9_\-]{16,}(['\"]?)"),
    re.compile(r"(?i)(password\s*[:=]\s*['\"]?)[^'\"\s]{6,}(['\"]?)"),
    re.compile(r"(?i)(secret\s*[:=]\s*['\"]?)[^'\"\s]{6,}(['\"]?)"),
    re.compile(r"\b(?:\d{4}[ -]?){3}\d{4}\b"),
    re.compile(r"sk-[a-zA-Z0-9_\-]{20,}"),
    re.compile(r"AIza[0-9A-Za-z-_]{35}"),
)


def sanitize_prompt(text: str) -> str:
    """Removes sensitive keys, passwords, and tokens from prompt text before logging or storing."""
    if not text:
        return ""
    sanitized = text
    for env_var in _SENSITIVE_KEY_ENV_VARS:
        val = os.getenv(env_var, "").strip("'\" \t\r\n")
        if val and len(val) >= 6:
            sanitized = sanitized.replace(val, f"{val[:3]}...{val[-3:]}")
    for pattern in _SENSITIVE_PROMPT_PATTERNS:
        sanitized = pattern.sub("[REDACTED_CREDENTIAL]", sanitized)
    return sanitized


__all__ = [
    "SENSITIVE_FIELD_NAMES",
    "is_sensitive_field_name",
    "redact_secret_text",
    "redact_structured_data",
    "sanitize_prompt",
]
