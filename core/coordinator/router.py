"""
Fast Router for Sam V2 Coordinator.

Categorizes user requests into fast-path vs heavy planning path,
or immediate confirmation/cancellation intents, using lightweight heuristics
and Qwen3-1.7B-int4-ov (FAST_LOCAL) via ModelResourceManager.
"""

from __future__ import annotations

import re
import logging
from enum import Enum
from typing import Optional, Dict, Any

from models.resource_manager.interfaces import IModelResourceManager
from models.resource_manager.requests import ModelRequest, ModelRole, ModelPriority

logger = logging.getLogger("SAM.V2.FastRouter")


class RoutingDecision(str, Enum):
    CONFIRMATION  = "CONFIRMATION"   # User answering a pending confirmation ("yes", "approve", "deny")
    CANCELLATION  = "CANCELLATION"   # User interrupting/cancelling active tasks ("cancel that", "stop")
    FAST_ACTION   = "FAST_ACTION"    # Unambiguous single-command action executed via single-node TaskGraph
    FAST_PATH     = "FAST_PATH"      # Simple conversational turn or straightforward query
    PLANNING_PATH = "PLANNING_PATH"  # Complex, multi-command, or dependency-heavy request


# Deterministic pattern sets for high-confidence zero-latency classification
CONFIRMATION_AFFIRMATIVE = {
    "yes", "yep", "yeah", "y", "sure", "confirm", "proceed", "approve", "do it", "go ahead", "ok", "okay"
}
CONFIRMATION_NEGATIVE = {
    "no", "nope", "cancel", "deny", "abort", "don't", "dont", "do not"
}

CANCELLATION_PATTERNS = [
    r"^(?:cancel|stop|abort)(?:\s+(?:that|it|the task|the previous task|everything|all))?$",
    r"^never\s*mind$",
    r"^stop\s+what\s+you(?:'re|\s+are)\s+doing$",
]

# Indicators of multi-command or complex reasoning
COMPLEX_INDICATORS = [
    r"\band\b",
    r"\bthen\b",
    r"\bafter\s+that\b",
    r"\balso\b",
    r"\bwhile\b",
    r"\bfirst\b.*\bsecond\b",
    r"\bcreate\b.*\band\b",
    r"\bdownload\b.*\band\b",
    r"\bsearch\b.*\band\b",
    r"\bsend\b",
    r"\bmessage\b",
    r"\bwhatsapp\b",
    r"\bdelete\b",
    r"\bremove\b",
]

FAST_ACTION_PATTERNS = [
    (r"^(?:open|show|list|inspect)\s+(?:the\s+)?(?:my\s+)?project(?:\s+(?:folder|directory))?$", "files.list", {"directory_path": "."}),
    (r"^(?:list\s+(?:the\s+)?files|dir|ls)(?:\s+(?:in|at)\s+(.+))?$", "files.list", lambda m: {"directory_path": ("." if m.group(1) and "project" in m.group(1).lower() else (m.group(1).strip() if m.group(1) else "."))}),
    (r"^(?:open|launch|start)\s+spotify\s+(?:and|then|\,)\s+(?:play|listen\s+to)\s+(.+)$", "spotify.play", lambda m: {"query": re.sub(r'^(?:the\s+)?(?:song\s+)?', '', m.group(1).strip(), flags=re.IGNORECASE).strip()}),
    (r"^(?:play|listen\s+to)\s+(.+?)\s+(?:on|in)\s+spotify$", "spotify.play", lambda m: {"query": m.group(1).strip()}),
    (r"^(?:play|listen\s+to)\s+(?:the\s+song\s+|songs?\s+by\s+)?(.+?)(?:\s+songs?)?$", "spotify.play", lambda m: {"query": re.sub(r'^(?:the\s+)?(?:song\s+)?', '', m.group(1).strip(), flags=re.IGNORECASE).strip() if m.group(1).strip().lower() not in ("spotify", "music", "the music", "result", "the first result", "first result") else ""}),
    (r"^(?:open\s+spotify|play\s+spotify|play\s+music)$", "spotify.play", {}),
    (r"^(?:open|browse|go\s+to)\s+(https?://\S+)$", "browser.open", lambda m: {"url": m.group(1)}),
    (r"^open\s+browser$", "browser.open", {"url": "https://google.com"}),
    (r"^(?:open\s+(?:my\s+)?project\s+in\s+vs\s*code|open\s+vs\s*code|open\s+code)$", "vscode.open_workspace", {"workspace_path": "."}),
    (r"^(?:check\s+)?antigravity(?:\s+status)?$", "antigravity.status", {}),
    (r"^(?:find|search|lookup)\s+([A-Za-z0-9_\s]+)$", "whatsapp.search_contact", lambda m: {"query": m.group(1).strip()}),
]


class FastRouter:
    """
    Decides routing path for an incoming user turn.
    Guarantees that model requests pass through ModelResourceManager.
    """

    def __init__(self, model_manager: Optional[IModelResourceManager] = None):
        self.model_manager = model_manager

    def route(
        self,
        user_input: str,
        has_pending_confirmation: bool = False,
        has_active_tasks: bool = False,
        session_id: str = "default_session",
    ) -> RoutingDecision:
        """
        Classifies the incoming user text into a RoutingDecision.
        """
        cleaned = user_input.strip().lower()

        # 1. Check if this is an explicit confirmation response
        if has_pending_confirmation:
            # Single word or short phrase response
            words = cleaned.split()
            if len(words) <= 3:
                if any(w in CONFIRMATION_AFFIRMATIVE for w in words) or any(w in CONFIRMATION_NEGATIVE for w in words):
                    return RoutingDecision.CONFIRMATION

        # 2. Check if this is an explicit cancellation command
        for pat in CANCELLATION_PATTERNS:
            if re.match(pat, cleaned):
                return RoutingDecision.CANCELLATION

        # 3. Known compound single-action idioms (e.g., "open spotify and play <query>")
        compound_spotify = re.match(r'^(?:open|launch|start)\s+spotify\s+(?:and|then|\,)\s+(?:play|listen\s+to)\s+(.+)$', cleaned)
        if compound_spotify:
            return RoutingDecision.FAST_ACTION

        # 4. Check for multi-command compound requests
        for pattern in COMPLEX_INDICATORS:
            if re.search(pattern, cleaned):
                return RoutingDecision.PLANNING_PATH

        # 5. Check for direct unambiguous single-action fast path
        for pat, tool_name, args in FAST_ACTION_PATTERNS:
            if re.match(pat, cleaned):
                return RoutingDecision.FAST_ACTION

        # 6. If long or multi-sentence, route to planning
        if len(cleaned.split(".")) > 2 or len(cleaned.split(";")) > 1 or len(cleaned.split()) > 15:
            return RoutingDecision.PLANNING_PATH

        # 7. Fast Path default for simple conversational commands / queries
        return RoutingDecision.FAST_PATH

    def create_fast_task(self, user_input: str) -> Optional[Dict[str, Any]]:
        """
        Returns structured tool call details if user_input matches an unambiguous fast action.
        """
        cleaned = user_input.strip().lower()
        for pat, tool_name, args_def in FAST_ACTION_PATTERNS:
            m = re.match(pat, cleaned)
            if m:
                if callable(args_def):
                    args = args_def(m)
                else:
                    args = dict(args_def)
                return {
                    "tool_name": tool_name,
                    "tool_args": args,
                    "goal": user_input.strip(),
                }
        return None
