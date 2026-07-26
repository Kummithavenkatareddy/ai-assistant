"""
Intent planner for Buddy.

Uses Gemini to convert natural-language voice commands into a structured
IntentResult. Falls back gracefully if Gemini is unavailable.
"""

from dataclasses import dataclass, field
from typing import Any, Optional

from brain.gemini_client import ask_gemini, AIUnavailableException
from brain.rule_engine import RuleEngine
from logs.logger import logger
from core.intent_result import IntentResult

_rule_engine = RuleEngine()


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
    "describe_screen":       {"question"},
    "screen_summary":        {"question"},
    "screen_error_analysis": {"question"},
    "click_element":         set(),
    "input_text":            {"text"},
    "unknown":        set(),
    "ai_unavailable": set(),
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
        return IntentResult(
            action="unknown",
            parameters={"reason": f"Unsupported action: {action}"},
            raw=data,
            source="gemini"
        )

    required_keys = _ACTION_SCHEMAS[action]
    missing = required_keys - data.keys()
    if missing:
        logger.error(
            f"[Planner] Action '{action}' missing required keys: {missing} | data={data!r}"
        )
        return None

    # Build parameters dict from all keys except 'action'
    parameters = {k: v for k, v in data.items() if k != "action"}
    target = data.get("target")
    return IntentResult(
        action=action,
        target=target,
        parameters=parameters,
        raw=data,
        source="gemini"
    )


def analyze_intent(text: str) -> Any:
    """
    Convert natural-language user text into structured IntentResult(s).
    Delegates to the unified llm_router.
    """
    from core.llm_router import route_intent
    return route_intent(text)


