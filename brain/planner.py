"""
Intent planner for Buddy.

Uses Gemini to convert natural-language voice commands into a structured
IntentResult. Falls back gracefully if Gemini is unavailable.
"""

from dataclasses import dataclass, field
from typing import Any, Optional

from brain.gemini_client import ask_gemini
from logs.logger import logger


@dataclass
class IntentResult:
    """Structured result from intent detection."""
    action: str
    params: dict[str, Any] = field(default_factory=dict)
    raw: Optional[dict] = field(default=None, repr=False)


# ---------------------------------------------------------------------------
# Known actions and their required/optional parameter keys
# ---------------------------------------------------------------------------

_ACTION_SCHEMAS: dict[str, set[str]] = {
    "open_app":       {"target"},
    "close_app":      {"target"},
    "browser_open":   {"url"},
    "browser_search": {"engine", "query"},
    "whatsapp_send":  {"contact", "message"},
    "memory_store":   {"category", "key", "value"},
    "memory_recall":  {"query"},
    "memory_forget":  {"category", "key"},
    "terminal_run":   {"command"},
    "screen_analyze": {"question"},
    "unknown":        set(),
}


def _validate_action(data: dict) -> Optional[IntentResult]:
    """
    Validate that the Gemini response matches a known action schema.

    Returns an IntentResult on success, or None if validation fails.
    """
    action = data.get("action", "").lower()

    if action not in _ACTION_SCHEMAS:
        logger.warning(f"[Planner] Unknown action '{action}' in Gemini response.")
        # Treat unknown action gracefully instead of crashing
        return IntentResult(action="unknown", params={"reason": f"Unsupported action: {action}"}, raw=data)

    required_keys = _ACTION_SCHEMAS[action]
    missing = required_keys - data.keys()
    if missing:
        logger.error(
            f"[Planner] Action '{action}' missing required keys: {missing} | data={data!r}"
        )
        return None

    # Build params dict from all keys except 'action'
    params = {k: v for k, v in data.items() if k != "action"}
    return IntentResult(action=action, params=params, raw=data)


def analyze_intent(text: str) -> IntentResult:
    """
    Convert natural-language user text into a structured IntentResult via Gemini.

    Args:
        text: Transcribed voice command from the user.

    Returns:
        IntentResult with action and parameters.
    """
    if not text or not text.strip():
        return IntentResult(action="unknown", params={"reason": "Empty input"})

    logger.info(f"[Planner] Analyzing: {text!r}")

    gemini_data = ask_gemini(text)

    if gemini_data is None:
        logger.error("[Planner] Gemini returned no usable data.")
        return IntentResult(action="unknown", params={"reason": "Gemini unavailable or malformed response"})

    result = _validate_action(gemini_data)
    if result is None:
        logger.error(f"[Planner] Rejecting malformed Gemini response: {gemini_data!r}")
        return IntentResult(action="unknown", params={"reason": "Malformed action schema"})

    logger.info(f"[Planner] Intent resolved → action={result.action!r}, params={result.params}")
    return result
