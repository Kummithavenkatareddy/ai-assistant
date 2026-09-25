"""
Intent Router for Sam.
Provides route_intent and fast_classify_intent interfaces.
"""

from typing import Optional, Dict, Any
from core.fast_router import fast_classify_intent, OPEN_APPS, SYSTEM_ACTIONS
from logs.logger import logger


def route_intent(text: str) -> Optional[Dict[str, Any]]:
    """
    Evaluates input text against direct matching rules for local actions.
    Backward-compatible entry point returning dict or None.
    """
    if not text or not text.strip():
        return None

    classified = fast_classify_intent(text)
    if classified["classification"] == "ACTION":
        intent_type = classified.get("intent_type")
        if intent_type == "open_app":
            app = classified["plan"][0].get("target")
            return {"type": "OPEN_APP", "app": app, "confidence": 1.0}
        elif intent_type == "system_action":
            act = classified["plan"][0].get("action")
            return {"type": "SYSTEM_ACTION", "action": act}
        elif intent_type == "browser_open":
            url = classified["plan"][0].get("url")
            return {"type": "BROWSER_OPEN", "url": url}
        elif intent_type == "whatsapp_send":
            step = classified["plan"][0]
            return {"type": "WHATSAPP_SEND", "contact": step.get("contact"), "message": step.get("message")}
        elif intent_type in ("spotify_compound_play", "spotify_play"):
            plan_step = classified["plan"][-1]
            q = plan_step.get("query", "")
            return {"type": "SPOTIFY_PLAY", "query": q, "confidence": 1.0}
        elif intent_type == "spotify_search":
            plan_step = classified["plan"][-1]
            q = plan_step.get("query", "")
            return {"type": "SPOTIFY_SEARCH", "query": q, "confidence": 1.0}

    return None

__all__ = ["route_intent", "fast_classify_intent", "OPEN_APPS", "SYSTEM_ACTIONS"]
