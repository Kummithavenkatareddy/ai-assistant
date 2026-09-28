"""
Memory Write Policy and Sanitization Boundary for Sam Persistent Memory (R3).

Responsibilities:
1. Determines whether input/event should become persistent long-term memory.
2. Rejects and redacts secrets, credentials, API keys, tokens, and passwords.
3. Filters out transient tasks ("open spotify", "search buses", "click button").
4. Recognizes explicit remember/forget commands.
5. Resolves deduplication and contradiction semantics with lifecycle states.
"""

from __future__ import annotations

import re
from typing import Optional, List, Dict, Any, Tuple

from logs.logger import logger
from memory.models import (
    MemoryItem,
    MemoryType,
    MemoryStatus,
    SensitivityLevel,
    MemoryPolicyDecision,
)
from memory.storage.sqlite_store import AuthoritativeMemoryStore, get_memory_store


# Regex patterns identifying secrets and credentials that must NEVER be persisted or embedded
SECRET_PATTERNS = [
    re.compile(r"(?i)(?:api[_-]?key|secret|token|password|auth|bearer)\s*[:=]\s*['\"]?([a-zA-Z0-9_\-\.]{12,})['\"]?"),
    re.compile(r"sk-[a-zA-Z0-9]{20,}"),
    re.compile(r"ghp_[a-zA-Z0-9]{20,}"),
    re.compile(r"AIza[0-9A-Za-z-_]{35}"),
    re.compile(r"-----BEGIN (?:RSA )?PRIVATE KEY-----"),
    re.compile(r"bearer\s+[a-zA-Z0-9_\-\.]{20,}", re.IGNORECASE),
]

# Patterns for transient operational commands that must NOT become long-term memory
TRANSIENT_COMMAND_PATTERNS = [
    re.compile(r"^(?:open|launch|start|run|close|quit|stop)\s+(?:spotify|chrome|youtube|whatsapp|browser|notepad|app)", re.IGNORECASE),
    re.compile(r"^(?:search|find|lookup|google)\s+(?:for\s+)?(?:buses|trains|flights|weather|tomorrow|today|tickets)", re.IGNORECASE),
    re.compile(r"^(?:play|pause|resume|skip|next|mute|unmute)", re.IGNORECASE),
    re.compile(r"^(?:scroll|click|type|press|navigate|zoom)", re.IGNORECASE),
    re.compile(r"^(?:yes|no|ok|okay|cancel|confirm|proceed|continue|tomorrow|today|now)$", re.IGNORECASE),
]

# Patterns for explicit remember commands
REMEMBER_PREFIXES = [
    re.compile(r"^(?:please\s+)?remember\s+(?:that\s+)?(?:i\s+prefer\s+|my\s+|i\s+like\s+|i\s+am\s+|i\s+have\s+|)(.*)", re.IGNORECASE),
    re.compile(r"^(?:please\s+)?keep\s+in\s+mind\s+(?:that\s+)?(.*)", re.IGNORECASE),
    re.compile(r"^(?:please\s+)?note\s+(?:that\s+)?(.*)", re.IGNORECASE),
]

# Patterns for explicit forget commands
FORGET_PREFIXES = [
    re.compile(r"^(?:please\s+)?forget\s+(?:that\s+|about\s+|what\s+i\s+told\s+you\s+about\s+)?(.*)", re.IGNORECASE),
    re.compile(r"^(?:please\s+)?delete\s+memory\s+(?:about\s+)?(.*)", re.IGNORECASE),
    re.compile(r"^(?:please\s+)?erase\s+(?:that\s+|memory\s+about\s+)?(.*)", re.IGNORECASE),
]


class MemoryPolicy:
    """
    Authoritative memory policy evaluator.
    Decides write paths, sanitization, and lifecycle transitions.
    """

    def __init__(self, store: Optional[AuthoritativeMemoryStore] = None) -> None:
        self.store = store or get_memory_store()

    def sanitize(self, text: str) -> Tuple[str, bool]:
        """
        Sanitizes text by checking for secrets.
        Returns (sanitized_text, contains_secret_bool).
        """
        if not text:
            return "", False

        sanitized = text
        found_secret = False

        for pat in SECRET_PATTERNS:
            if pat.search(sanitized):
                found_secret = True
                sanitized = pat.sub("[REDACTED_SECRET]", sanitized)

        return sanitized, found_secret

    def is_transient_command(self, text: str) -> bool:
        """Determines if the text is a transient action that shouldn't persist."""
        clean = (text or "").strip()
        for pat in TRANSIENT_COMMAND_PATTERNS:
            if pat.search(clean):
                return True
        return False

    def parse_explicit_remember(self, text: str) -> Optional[str]:
        """Extracts candidate memory payload from explicit remember statements."""
        clean = (text or "").strip()
        for pat in REMEMBER_PREFIXES:
            m = pat.match(clean)
            if m:
                extracted = m.group(1).strip()
                if extracted:
                    return extracted
        return None

    def parse_explicit_forget(self, text: str) -> Optional[str]:
        """Extracts candidate target from explicit forget statements."""
        clean = (text or "").strip()
        for pat in FORGET_PREFIXES:
            m = pat.match(clean)
            if m:
                extracted = m.group(1).strip()
                if extracted:
                    return extracted
        return None

    def _infer_key_and_type(self, statement: str) -> Tuple[str, str, MemoryType]:
        """Infers structured key, normalized value, and MemoryType from natural language."""
        stmt = statement.strip().lower()

        # Theme / UI Preferences
        if "dark mode" in stmt or "dark theme" in stmt:
            return "ui.theme", "dark", MemoryType.PREFERENCE
        if "light mode" in stmt or "light theme" in stmt:
            return "ui.theme", "light", MemoryType.PREFERENCE

        # Project Facts
        if "main project" in stmt or "primary project" in stmt or "project is" in stmt:
            match = re.search(r"(?:project\s+(?:is|named)\s+)([\w\-\.]+)", stmt)
            val = match.group(1).strip().rstrip(".") if match else statement
            return "user.project", val.title(), MemoryType.PROJECT_FACT

        # Food / Drink Preferences
        if "prefer coffee" in stmt or "like coffee" in stmt:
            return "preference.beverage", "coffee", MemoryType.PREFERENCE
        if "prefer tea" in stmt or "like tea" in stmt:
            return "preference.beverage", "tea", MemoryType.PREFERENCE

        # Music Preferences
        if "music" in stmt or "songs" in stmt:
            return "preference.music", statement, MemoryType.PREFERENCE

        # Generic Fact
        return "", statement, MemoryType.FACT

    def evaluate_input(self, text: str, user_id: str = "default_user") -> MemoryPolicyDecision:
        """
        Evaluates input text to determine if it should be persisted, rejected, or ignored.
        """
        if not text or not text.strip():
            return MemoryPolicyDecision(
                should_persist=False,
                action="IGNORE",
                reason="EMPTY_INPUT"
            )

        clean = text.strip()

        # 1. Security Check: Reject secrets
        sanitized_text, has_secret = self.sanitize(clean)
        if has_secret:
            logger.warning("[MemoryPolicy] Rejected memory write: detected credentials/secret pattern.")
            return MemoryPolicyDecision(
                should_persist=False,
                action="REJECT",
                sanitized_content="",
                reason="SENSITIVE_DATA_REJECTED"
            )

        # 2. Transient Action Filter
        if self.is_transient_command(clean):
            return MemoryPolicyDecision(
                should_persist=False,
                action="IGNORE",
                reason="TRANSIENT_TASK_COMMAND"
            )

        # 3. Explicit Remember
        remember_payload = self.parse_explicit_remember(clean)
        is_explicit = remember_payload is not None
        target_statement = remember_payload if is_explicit else clean

        # Also detect preference language even without explicit "remember"
        is_implicit_pref = any(k in target_statement.lower() for k in ["i prefer ", "my favorite ", "i like using "])

        if not (is_explicit or is_implicit_pref):
            # Not a long-term memory candidate
            return MemoryPolicyDecision(
                should_persist=False,
                action="IGNORE",
                reason="NOT_PERSISTENT_MEMORY_CANDIDATE"
            )

        # Infer key, value, and memory type
        key, val, mem_type = self._infer_key_and_type(target_statement)

        # 4. Deduplication & Contradiction Resolution against Authoritative Store
        if key:
            existing = self.store.get_by_key(key=key, memory_type=mem_type, user_id=user_id)
            if existing:
                # Compare values
                if existing.value.lower() == val.lower():
                    # Exact duplicate -> Update access or ignore
                    return MemoryPolicyDecision(
                        should_persist=False,
                        memory_type=mem_type,
                        action="IGNORE",
                        key=key,
                        value=val,
                        sanitized_content=target_statement,
                        reason="EXACT_DUPLICATE_EXISTS",
                        existing_memory_id=existing.memory_id,
                    )
                else:
                    # Contradiction: New value for same key -> SUPERSEDE old memory
                    return MemoryPolicyDecision(
                        should_persist=True,
                        memory_type=mem_type,
                        action="SUPERSEDE",
                        key=key,
                        value=val,
                        sanitized_content=target_statement,
                        confidence=1.0,
                        importance=7.0 if is_explicit else 5.0,
                        reason=f"CONTRADICTION_SUPERSEDE_KEY({key})",
                        existing_memory_id=existing.memory_id,
                    )

        # New memory candidate
        return MemoryPolicyDecision(
            should_persist=True,
            memory_type=mem_type,
            action="CREATE",
            key=key,
            value=val,
            sanitized_content=target_statement,
            confidence=1.0 if is_explicit else 0.85,
            importance=8.0 if is_explicit else 5.0,
            reason="EXPLICIT_REMEMBER" if is_explicit else "IMPLICIT_PREFERENCE",
        )


def get_memory_policy() -> MemoryPolicy:
    return MemoryPolicy()
