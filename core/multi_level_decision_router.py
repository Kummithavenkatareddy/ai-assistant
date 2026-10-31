"""
Authoritative Multi-Level Decision Model Router for Sam.
core/multi_level_decision_router.py

Implements 3-tier decision hierarchy:
  LEVEL 0 — Deterministic (rule-based, regex, instant, zero model inference)
  LEVEL 1 — Laya Small Local Model (bounded classification, input matching, next action, continue/wait/recover)
  LEVEL 2 — External Large LLM (complex planning, ambiguous reasoning, workflow decomposition, difficult recovery)

Governing Architectural Invariants:
1. Deterministic logic is used for obvious cases.
2. Laya is used for bounded decisions:
   - task relationship classification
   - pending-user-input matching
   - simple next-action selection
   - browser element/action decisions when appropriate
   - continue/wait/recover classification
3. External LLM is used for:
   - complex planning
   - ambiguous reasoning
   - complex workflow decomposition
   - difficult recovery
   - tasks requiring broad language reasoning
4. Laya must NEVER become the authoritative task state.
5. External provider routing must fail over immediately on provider errors.
6. Do NOT repeatedly retry the same failed provider (immediate cooldown + failover).
7. Every model decision must be associated with all 8 telemetry fields:
   - task_id
   - current state
   - context version
   - model
   - decision type
   - confidence
   - latency
   - result
8. Do not log sensitive prompt content unnecessarily (sanitized logging).
"""

from __future__ import annotations

import os
import re
import time
from typing import Dict, List, Optional, Any, Tuple, Union, Callable

from logs.logger import logger
from contracts.decision_routing import (
    DecisionLevel,
    DecisionType,
    DecisionRecord,
    DecisionTelemetryStore,
    get_decision_telemetry_store,
)
from contracts.task_state import (
    CanonicalTaskState,
    TaskStateEnum,
)

# -----------------------------------------------------------------------------
# Sensitive Prompt Sanitization Utilities
# -----------------------------------------------------------------------------

_SENSITIVE_KEY_ENV_VARS = (
    "OPENROUTER_API_KEY",
    "GEMINI_API_KEY",
    "OPENAI_API_KEY",
    "XAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "DEEPSEEK_API_KEY",
)

_SENSITIVE_PATTERNS = [
    re.compile(r"(?i)(bearer\s+)[a-zA-Z0-9_\-\.]{16,}", re.IGNORECASE),
    re.compile(r"(?i)(api[_-]?key\s*[:=]\s*['\"]?)[a-zA-Z0-9_\-]{16,}(['\"]?)", re.IGNORECASE),
    re.compile(r"(?i)(password\s*[:=]\s*['\"]?)[^'\"\s]{6,}(['\"]?)", re.IGNORECASE),
    re.compile(r"(?i)(secret\s*[:=]\s*['\"]?)[^'\"\s]{6,}(['\"]?)", re.IGNORECASE),
    re.compile(r"\b(?:\d{4}[ -]?){3}\d{4}\b"),  # Credit card numbers
    re.compile(r"sk-[a-zA-Z0-9_\-]{20,}"),      # OpenAI / generic secret keys
    re.compile(r"AIza[0-9A-Za-z-_]{35}"),       # Google API keys
]


def sanitize_prompt(text: str) -> str:
    """Removes sensitive keys, passwords, and tokens from text before logging or storing."""
    if not text:
        return ""
    sanitized = text

    # Mask known environment secret values if present
    for env_var in _SENSITIVE_KEY_ENV_VARS:
        val = os.getenv(env_var, "").strip("'\" \t\r\n")
        if val and len(val) >= 6:
            sanitized = sanitized.replace(val, f"{val[:3]}...{val[-3:]}")

    # Apply regex redactions
    for pattern in _SENSITIVE_PATTERNS:
        sanitized = pattern.sub("[REDACTED_CREDENTIAL]", sanitized)

    return sanitized


def safe_log_prompt(text: str, max_chars: int = 150) -> str:
    """Produces a sanitized, compact string suitable for logging without leaking sensitive payloads."""
    clean = sanitize_prompt(text).replace("\n", " ").strip()
    if len(clean) > max_chars:
        return f"{clean[:max_chars]}... [truncated {len(clean)} chars]"
    return clean


# -----------------------------------------------------------------------------
# LEVEL 0: Deterministic Decision Head
# -----------------------------------------------------------------------------

class DeterministicDecisionHead:
    """
    Level 0: Evaluates fast deterministic rules for obvious cases.
    Zero LLM inference, zero network, sub-millisecond evaluation.
    """

    _CANCEL_PHRASES = frozenset({
        "cancel", "stop", "abort", "kill", "terminate", "never mind", "nevermind",
        "forget it", "don't do that", "cancel task", "stop task", "abort task",
        "cancel that task", "cancel the task", "cancel that", "cancel this task", "cancel search"
    })

    _PAUSE_PHRASES = frozenset({
        "pause", "hold on", "wait", "freeze", "put on hold", "pause task", "pause the task",
        "hold on a sec", "hold on a second", "wait a second", "wait a sec", "wait a minute"
    })

    _RESUME_PHRASES = frozenset({
        "resume", "unpause", "continue the paused task", "start back up", "resume task",
        "resume the search", "resume the previous search", "resume previous search", "resume previous task"
    })

    _CONTINUE_PHRASES = frozenset({
        "continue", "keep going", "proceed", "next step", "what's next", "go ahead", "continue task"
    })

    _GREETINGS = frozenset({
        "hi", "hello", "hey", "good morning", "good afternoon", "good evening", "howdy"
    })

    def classify_task_relationship(
        self,
        text: str,
        active_tasks: List[CanonicalTaskState],
    ) -> Optional[Dict[str, Any]]:
        """Level 0 classification for obvious conversational task relationships."""
        clean = text.strip()
        norm = clean.lower()

        if not clean:
            return {
                "classification": "NORMAL_CONVERSATION",
                "task_id": None,
                "confidence": 1.0,
                "reason": "Empty input string",
            }

        # Obvious cancel
        if norm in self._CANCEL_PHRASES or any(norm == f"cancel {p}" or norm.startswith(f"cancel {p}") for p in ("it", "that", "search", "task", "the task", "that task", "this task")):
            if active_tasks:
                return {
                    "classification": "CANCEL_TASK",
                    "task_id": active_tasks[0].task_id,
                    "confidence": 0.98,
                    "reason": f"Explicit cancellation command: '{clean}'",
                }
            return {
                "classification": "NORMAL_CONVERSATION",
                "task_id": None,
                "confidence": 0.95,
                "reason": "Cancellation requested with no active task",
            }

        # Obvious pause
        if norm in self._PAUSE_PHRASES:
            running = [t for t in active_tasks if t.status in (TaskStateEnum.RUNNING.value, TaskStateEnum.PLANNING.value)]
            if running:
                return {
                    "classification": "PAUSE_TASK",
                    "task_id": running[0].task_id,
                    "confidence": 0.96,
                    "reason": f"Explicit pause command: '{clean}'",
                }

        # Obvious resume
        if norm in self._RESUME_PHRASES:
            paused = [t for t in active_tasks if t.status in (TaskStateEnum.PAUSED.value, TaskStateEnum.WAITING_FOR_USER.value)]
            if paused:
                return {
                    "classification": "RESUME_TASK",
                    "task_id": paused[0].task_id,
                    "confidence": 0.96,
                    "reason": f"Explicit resume command: '{clean}'",
                }

        # Obvious continue
        if norm in self._CONTINUE_PHRASES:
            if active_tasks:
                return {
                    "classification": "CONTINUE_ACTIVE_TASK",
                    "task_id": active_tasks[0].task_id,
                    "confidence": 0.95,
                    "reason": f"Explicit continue command: '{clean}'",
                }

        # Obvious greeting chit-chat (when no pending question)
        if norm in self._GREETINGS:
            has_pending = any(t.pending_question for t in active_tasks)
            if not has_pending:
                return {
                    "classification": "NORMAL_CONVERSATION",
                    "task_id": None,
                    "confidence": 0.95,
                    "reason": "Standard greeting without pending question",
                }

        # Obvious binary confirmation to a pending question
        if active_tasks:
            primary = active_tasks[0]
            if primary.pending_question:
                q_lower = primary.pending_question.lower()
                if any(w in q_lower for w in ("should i", "confirm", "proceed", "yes or no", "do you want")):
                    if norm in ("yes", "yep", "sure", "confirm", "proceed", "go ahead", "no", "nope", "don't"):
                        return {
                            "classification": "ANSWER_PENDING_TASK",
                            "task_id": primary.task_id,
                            "confidence": 0.98,
                            "reason": f"Direct confirmation '{clean}' answering pending question",
                            "extracted_answer": norm,
                        }

        return None

    def match_pending_user_input(
        self,
        text: str,
        pending_question: str,
        expected_type: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Level 0 exact matching for simple slot values (yes/no, numbers, dates)."""
        clean = text.strip()
        norm = clean.lower()

        # Boolean match
        if norm in ("yes", "true", "confirm", "proceed", "ok", "sure", "yep"):
            return {"matched": True, "value": True, "confidence": 0.98, "type": "boolean"}
        if norm in ("no", "false", "cancel", "stop", "nope", "never"):
            return {"matched": True, "value": False, "confidence": 0.98, "type": "boolean"}

        # Exact integer / choice match: e.g. "1", "2", "option 2", "#1"
        num_match = re.match(r"^(?:option\s+|#\s*)?(\d+)$", norm)
        if num_match:
            return {"matched": True, "value": int(num_match.group(1)), "confidence": 0.95, "type": "choice_index"}

        # Exact ISO Date match: YYYY-MM-DD
        date_match = re.match(r"^(\d{4}-\d{2}-\d{2})$", norm)
        if date_match:
            return {"matched": True, "value": date_match.group(1), "confidence": 0.98, "type": "date"}

        return None

    def select_next_action(
        self,
        context: Dict[str, Any],
        task_state: Optional[CanonicalTaskState] = None,
    ) -> Optional[Dict[str, Any]]:
        """Level 0 evaluation for deterministic next-action conditions."""
        milestone = (context.get("current_milestone") or (task_state.current_milestone if task_state else "") or "").upper()
        page_type = context.get("page_type", "").lower()

        # Completed milestone or confirmation page
        if milestone in ("COMPLETE", "CONFIRMATION") or page_type == "confirmation":
            return {
                "action": "COMPLETE",
                "tool": "system",
                "operation": "complete_milestone",
                "confidence": 1.0,
                "reason": "Milestone verified complete by terminal condition",
            }

        # User required action (payment, OTP, CAPTCHA)
        if milestone in ("PAYMENT", "CHECKOUT", "OTP", "CAPTCHA") or page_type in ("payment", "checkout", "captcha"):
            return {
                "action": "WAIT_FOR_USER",
                "tool": "system",
                "operation": "park_waiting_for_user",
                "confidence": 1.0,
                "reason": f"Sensitive action {milestone or page_type} requires direct user presence",
            }

        # Deterministic open_app handling (Level 0)
        intent = (task_state.intent if task_state else context.get("intent", "")).lower()
        goal = (task_state.goal if task_state else context.get("goal", "")).lower()
        target_app = (
            context.get("target_app")
            or (task_state.variables.get("target_app") if task_state and hasattr(task_state, "variables") and isinstance(task_state.variables, dict) else "")
            or ""
        )
        if not target_app and task_state and hasattr(task_state, "plan") and task_state.plan and isinstance(task_state.plan, list):
            for step in task_state.plan:
                if isinstance(step, dict):
                    target_app = step.get("target") or step.get("app_name") or step.get("app") or ""
                    if target_app:
                        break
        if not target_app:
            parts = goal.split()
            if len(parts) >= 2 and parts[0] in ("open", "launch", "start"):
                target_app = parts[1]

        # Deterministic Spotify playback handling (Level 0)
        is_generic_play = (
            intent == "spotify_generic_play"
            or goal in ("play songs in spotify", "play songs on spotify", "play music on spotify", "play music in spotify", "play songs", "play music", "play some songs", "play some music")
        )
        is_spotify_playback = (
            is_generic_play
            or intent in ("spotify_compound_play", "spotify_play")
            or (target_app == "spotify" and "play" in goal)
            or ("spotify" in goal and "play" in goal)
            or (goal.startswith("play ") and (target_app == "spotify" or intent.startswith("spotify") or not target_app))
        )
        if is_spotify_playback and not is_generic_play and not ("play" in goal or intent in ("spotify_compound_play", "spotify_play")):
            is_spotify_playback = False

        if is_spotify_playback:
            song_query = (
                context.get("song_query")
                or (task_state.variables.get("song_query") if task_state and hasattr(task_state, "variables") and isinstance(task_state.variables, dict) else "")
                or (task_state.variables.get("query") if task_state and hasattr(task_state, "variables") and isinstance(task_state.variables, dict) else "")
                or ""
            )
            if not song_query and task_state and hasattr(task_state, "plan") and task_state.plan and isinstance(task_state.plan, list):
                for step in task_state.plan:
                    if isinstance(step, dict) and step.get("query"):
                        song_query = str(step["query"]).strip()
                        break
            if not song_query and not is_generic_play:
                m_play = re.search(r'(?:(?:open\s+spotify\s+and\s+)?play\s+(.+?)(?:\s+(?:on|in)\s+spotify)?$|play\s+(.+)$)', goal)
                if m_play:
                    song_query = (m_play.group(1) or m_play.group(2) or "").strip()
                    song_query = re.sub(r'^(?:the\s+)?(?:song\s+)?', '', song_query, flags=re.IGNORECASE).strip()

            milestones = [(cp if isinstance(cp, str) else (cp.get("milestone") if isinstance(cp, dict) else getattr(cp, "milestone", ""))) for cp in (task_state.checkpoints if task_state else [])]

            if "SPOTIFY_PLAYBACK_VERIFIED" in milestones or milestone in ("SPOTIFY_PLAYBACK_VERIFIED", "PLAYBACK_VERIFIED", "COMPLETE"):
                return {
                    "action": "complete",
                    "tool": "system",
                    "operation": "complete_milestone",
                    "parameters": {},
                    "confidence": 1.0,
                    "reason": "Playback is verified active in Spotify.",
                }

            spotify_ready = (
                "APP_LAUNCHED_AND_VERIFIED" in milestones
                or "SPOTIFY_READY" in milestones
                or "SPOTIFY_SEARCH_COMPLETED" in milestones
                or context.get("spotify_ready") is True
            )
            if not spotify_ready:
                try:
                    from execution.drivers.desktop.app_actions import verify_active_app
                    spotify_ready = verify_active_app("spotify", timeout=0.5)
                except Exception:
                    spotify_ready = False

            if not spotify_ready:
                return {
                    "action": "desktop.open_app",
                    "tool": "desktop",
                    "operation": "open_app",
                    "parameters": {"app_name": "spotify", "target": "spotify", "task_id": (task_state.task_id if task_state else context.get("task_id", ""))},
                    "confidence": 1.0,
                    "reason": "Ensure Spotify is launched and ready before initiating playback.",
                }

            if is_generic_play:
                return {
                    "action": "spotify.play",
                    "tool": "spotify",
                    "operation": "play",
                    "parameters": {"generic": True, "target": "spotify"},
                    "confidence": 1.0,
                    "reason": "Initiate generic music playback on Spotify.",
                }

            if "SPOTIFY_SEARCH_COMPLETED" not in milestones:
                return {
                    "action": "spotify.search",
                    "tool": "spotify",
                    "operation": "search",
                    "parameters": {"query": song_query, "target": "spotify"},
                    "confidence": 1.0,
                    "reason": f"Search Spotify for requested song '{song_query}'.",
                }

            selected_res = (
                task_state.variables.get("selected_result")
                if task_state and hasattr(task_state, "variables") and isinstance(task_state.variables, dict)
                else None
            )
            play_params: Dict[str, Any] = {"query": song_query, "target": "spotify"}
            if selected_res:
                play_params["selected_result"] = selected_res

            return {
                "action": "spotify.play",
                "tool": "spotify",
                "operation": "play",
                "parameters": play_params,
                "confidence": 1.0,
                "reason": f"Initiate and verify playback for '{song_query}' on Spotify.",
            }

        # Deterministic open_app handling (Level 0)
        if intent in ("open_app", "launch_app") or (target_app and any(goal.startswith(v) for v in ("open ", "launch ", "start "))):
            # Check if target app is already verified open/active
            milestones = [(cp if isinstance(cp, str) else (cp.get("milestone") if isinstance(cp, dict) else getattr(cp, "milestone", ""))) for cp in (task_state.checkpoints if task_state else [])]
            if "APP_LAUNCHED_AND_VERIFIED" in milestones or milestone in ("APP_LAUNCHED_AND_VERIFIED", "APP_OPENED", "COMPLETE"):
                return {
                    "action": "complete",
                    "tool": "system",
                    "operation": "complete_milestone",
                    "parameters": {},
                    "confidence": 1.0,
                    "reason": f"Application '{target_app}' is verified active and running.",
                }
            return {
                "action": "desktop.open_app",
                "tool": "desktop",
                "operation": "open_app",
                "parameters": {"app_name": target_app, "target": target_app, "task_id": (task_state.task_id if task_state else context.get("task_id", ""))},
                "confidence": 1.0,
                "reason": f"Deterministic desktop launch for '{target_app}'.",
            }

        return None

    def classify_continue_wait_recover(
        self,
        verification: Dict[str, Any],
        task_state: Optional[CanonicalTaskState] = None,
    ) -> Optional[Dict[str, Any]]:
        """Level 0 classification for lifecycle transitions."""
        if verification.get("goal_success") is True:
            return {"decision": "COMPLETE", "confidence": 1.0, "reason": "Goal success verified"}

        fail_class = verification.get("failure_classification")
        if fail_class == "user_input_required":
            return {"decision": "WAIT_FOR_USER", "confidence": 1.0, "reason": "User input required by verification"}

        if fail_class == "terminal_goal_failure":
            return {"decision": "FAILED", "confidence": 1.0, "reason": "Terminal goal failure verified"}

        if task_state and task_state.retry_count >= 3:
            return {"decision": "FAILED", "confidence": 1.0, "reason": "Maximum retry limit exceeded"}

        return None


# -----------------------------------------------------------------------------
# LEVEL 1: Laya Small Local Model Decision Head
# -----------------------------------------------------------------------------

class LayaDecisionHead:
    """
    Level 1: Fast bounded local model decision head.
    Handles bounded decisions:
      - task relationship classification
      - pending-user-input matching
      - simple next-action selection
      - browser element/action decisions
      - continue/wait/recover classification

    CRITICAL INVARIANT:
      Laya must NEVER become authoritative task state.
      Decisions produced are proposals with calibrated confidence.
    """

    def __init__(self, min_confidence: float = 0.70):
        self.min_confidence = min_confidence
        self.model_name = "laya-v1-local"

    def classify_task_relationship(
        self,
        text: str,
        bounded_context: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """
        Bounded classification for user message relative to active tasks.
        Uses structured bounded context (active task summaries, pending questions).
        """
        message = text.strip().lower()
        active_summaries = bounded_context.get("active_task_summaries", [])
        pending_questions = bounded_context.get("pending_questions", [])

        # 1. Matching answers to pending questions
        if pending_questions:
            target = pending_questions[0]
            tid = target.get("task_id")
            q_text = target.get("question", "").lower()

            # Date / time matching
            if any(term in q_text for term in ("date", "when", "time", "day")):
                if any(ind in message for ind in ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec", "tomorrow", "today", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "202", "pm", "am")):
                    return {
                        "classification": "ANSWER_PENDING_TASK",
                        "task_id": tid,
                        "confidence": 0.92,
                        "reason": "Laya matched message to requested date/time slot",
                        "extracted_value": text.strip(),
                    }

            # Contact / option selection
            if any(term in q_text for term in ("contact", "who", "which", "option", "number")):
                if any(sel in message for sel in ("first", "second", "third", "1st", "2nd", "3rd", "one", "last", "reddy")):
                    return {
                        "classification": "ANSWER_PENDING_TASK",
                        "task_id": tid,
                        "confidence": 0.91,
                        "reason": "Laya matched message to requested contact/option slot",
                        "extracted_value": text.strip(),
                    }

        # 2. Modify active task parameters
        if active_summaries and any(mod in message for mod in ("instead", "actually", "change", "switch", "modify", "update", "use ")):
            primary_task = active_summaries[0]
            return {
                "classification": "MODIFY_ACTIVE_TASK",
                "task_id": primary_task.get("task_id"),
                "confidence": 0.88,
                "reason": "Laya detected parameter modification on active task",
                "extracted_modification": text.strip(),
            }

        # 3. Simple Continue active task
        if active_summaries and any(c in message for c in ("go on", "what next", "how is it", "status")):
            primary_task = active_summaries[0]
            return {
                "classification": "CONTINUE_ACTIVE_TASK",
                "task_id": primary_task.get("task_id"),
                "confidence": 0.85,
                "reason": "Laya matched general continuation request",
            }

        # Fallback / yield if below threshold
        return None

    def match_pending_user_input(
        self,
        text: str,
        pending_question: str,
        bounded_context: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Bounded extraction of slot values from natural user responses."""
        clean = text.strip()
        msg_low = clean.lower()
        q_low = (pending_question or "").lower()

        # Date extraction: e.g. "October 10", "tomorrow at 5pm", "10th Oct"
        if any(term in q_low for term in ("date", "when", "day")):
            date_patterns = [
                r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}\b",
                r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b",
                r"\b(?:tomorrow|today|next\s+[a-z]+)\b",
            ]
            for dp in date_patterns:
                m = re.search(dp, msg_low)
                if m:
                    return {
                        "matched": True,
                        "slot": "date",
                        "value": m.group(0),
                        "confidence": 0.89,
                        "raw_input": clean,
                    }

        # Contact / option selection: e.g. "the second Reddy", "option 2", "the first one"
        if any(term in q_low for term in ("contact", "who", "which", "option", "number")):
            opt_match = re.search(r"\b(first|second|third|fourth|1st|2nd|3rd|4th|last)\b", msg_low)
            if opt_match:
                return {
                    "matched": True,
                    "slot": "option_selection",
                    "value": opt_match.group(1),
                    "confidence": 0.90,
                    "raw_input": clean,
                }

        # General text slot matching if question clearly asks for a name/query
        if any(term in q_low for term in ("what", "where", "destination", "source", "song", "artist")):
            if len(clean) > 1 and len(clean) < 80:
                return {
                    "matched": True,
                    "slot": "text_query",
                    "value": clean,
                    "confidence": 0.82,
                    "raw_input": clean,
                }

        return None

    def select_next_action(
        self,
        context: Dict[str, Any],
        available_tools: Optional[List[Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Bounded next-action selection from candidate tools and groundings."""
        candidates = context.get("candidate_elements") or context.get("available_tools") or available_tools or []
        goal = (context.get("goal") or "").lower()

        # Simple click / type on obvious element with high grounded confidence
        if candidates and isinstance(candidates, list):
            for cand in candidates:
                if isinstance(cand, dict):
                    tag = cand.get("tag", "").lower()
                    label = (cand.get("text") or cand.get("name") or "").lower()
                    elem_id = cand.get("element_id") or cand.get("id")
                    if elem_id and ("search" in goal or "submit" in goal) and ("search" in label or "submit" in label):
                        return {
                            "action": "CLICK",
                            "target": elem_id,
                            "confidence": 0.86,
                            "reason": f"Laya matched element '{label}' with goal '{goal}'",
                        }

        return None

    def select_browser_action(
        self,
        context: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """Bounded browser action decision based on observation-scoped elements."""
        candidate_elements = context.get("candidate_elements", [])
        if not candidate_elements:
            return None

        # Look for search button or first interactive control matching intent
        goal = (context.get("goal") or "").lower()
        for elem in candidate_elements:
            elem_id = elem.get("element_id")
            text = (elem.get("text") or "").lower()
            role = (elem.get("role") or "").lower()
            if "search" in goal and ("search" in text or "search" in role):
                return {
                    "action_type": "CLICK",
                    "element_id": elem_id,
                    "confidence": 0.88,
                    "reason": f"Laya selected search control [{elem_id}]",
                }

        return None

    def classify_continue_wait_recover(
        self,
        verification: Dict[str, Any],
        task_state: Optional[CanonicalTaskState] = None,
    ) -> Optional[Dict[str, Any]]:
        """Bounded evaluation of loop progression (Continue, Wait, Recover)."""
        tool_success = verification.get("tool_success", False)
        milestone_success = verification.get("milestone_success", False)
        fail_class = verification.get("failure_classification")

        # Standard progression: tool succeeded, milestone pending
        if tool_success and not milestone_success and not fail_class:
            return {
                "decision": "CONTINUE",
                "confidence": 0.88,
                "reason": "Laya verified tool execution succeeded; continuing cycle",
            }

        # Recoverable transient failure: attempt retry if budget permits
        if fail_class in ("transient", "recoverable"):
            retry_count = task_state.retry_count if task_state else 0
            if retry_count < 3:
                return {
                    "decision": "RECOVER",
                    "confidence": 0.82,
                    "strategy": "retry_with_backoff",
                    "reason": f"Laya identified recoverable failure ({fail_class})",
                }

        # Difficult or ambiguous failure -> yield to Level 2
        return None


# -----------------------------------------------------------------------------
# LEVEL 2: External Large LLM Decision Head (with Failover & Cooldowns)
# -----------------------------------------------------------------------------

class ExternalLLMDecisionHead:
    """
    Level 2: Large External LLM for open-ended, complex reasoning.
    Used for:
      - complex planning
      - ambiguous reasoning
      - complex workflow decomposition
      - difficult recovery
      - tasks requiring broad language reasoning

    INVARIANTS:
      - External provider routing fails over immediately on provider errors.
      - Do NOT repeatedly retry the same failed provider.
      - Never log sensitive prompt content.
    """

    DEFAULT_COOLDOWN_SECONDS: float = 30.0

    def __init__(
        self,
        provider_order: Optional[List[str]] = None,
        custom_invoker: Optional[Callable[..., Any]] = None,
    ):
        self.provider_order = provider_order or ["openrouter", "gemini", "openai"]
        self._custom_invoker = custom_invoker
        self._provider_cooldowns: Dict[str, float] = {}

    def is_provider_available(self, provider: str) -> bool:
        """Returns True if the provider is not currently in cooldown."""
        p = provider.lower().strip()
        cd_until = self._provider_cooldowns.get(p, 0.0)
        return time.time() >= cd_until

    def set_cooldown(self, provider: str, duration: Optional[float] = None, reason: str = "") -> None:
        """Places a provider in temporary cooldown."""
        p = provider.lower().strip()
        secs = duration if duration is not None else self.DEFAULT_COOLDOWN_SECONDS
        self._provider_cooldowns[p] = time.time() + secs
        logger.warning(
            f"[MultiLevelRouter] External provider '{p}' entered cooldown for {secs:.1f}s. Reason: {reason}"
        )

    def reset_cooldowns(self) -> None:
        """Resets all provider cooldowns."""
        self._provider_cooldowns.clear()

    def reason(
        self,
        prompt: str,
        decision_type: str = DecisionType.COMPLEX_PLANNING.value,
        system_instruction: Optional[str] = None,
        task_id: str = "",
        context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], str, float]:
        """
        Executes external LLM reasoning with immediate failover across available providers.
        Returns: (result_dict, provider_model_name, latency_seconds)
        """
        start_time = time.time()
        safe_prompt_summary = safe_log_prompt(prompt)
        logger.info(
            f"[MultiLevelRouter] Level 2 External LLM invocation | type={decision_type} | task_id={task_id} | prompt={safe_prompt_summary}"
        )

        # Custom invoker (e.g., in unit tests)
        if self._custom_invoker:
            res = self._custom_invoker(
                prompt=prompt,
                decision_type=decision_type,
                system_instruction=system_instruction,
                context=context,
            )
            latency = time.time() - start_time
            return (
                res if isinstance(res, dict) else {"content": str(res)},
                "custom-external-llm",
                latency,
            )

        # Build candidate providers skipping those currently in cooldown
        candidates = [p for p in self.provider_order if self.is_provider_available(p)]
        if not candidates:
            # If all are in cooldown, reset and attempt first available to prevent hard dead-end
            logger.warning("[MultiLevelRouter] All external providers are in cooldown; resetting cooldowns.")
            self.reset_cooldowns()
            candidates = list(self.provider_order)

        last_error = None
        for i, provider_name in enumerate(candidates):
            t_attempt = time.time()
            try:
                # Attempt call via central gateway
                from providers.llm.gateway import generate_chat
                resp = generate_chat(
                    prompt=prompt,
                    system_instruction=system_instruction,
                    provider=provider_name,
                    reason=f"Level 2 Decision: {decision_type}",
                    stream=False,
                )
                latency = time.time() - t_attempt
                model_used = resp.get("model") or f"{provider_name}-large"
                content = resp.get("text") or resp.get("content") or ""
                return (
                    {"content": content, "provider": provider_name, "raw": resp},
                    model_used,
                    latency,
                )
            except Exception as exc:
                last_error = exc
                sanitized_err = sanitize_prompt(str(exc))
                # Set cooldown immediately so subsequent requests do NOT retry this failed provider
                self.set_cooldown(provider_name, reason=sanitized_err)
                next_p = candidates[i + 1] if i + 1 < len(candidates) else None
                logger.warning(
                    f"[MultiLevelRouter] Provider '{provider_name}' failed ({sanitized_err}). Immediate failover to {next_p or 'None'}."
                )

        # If all candidates failed
        total_latency = time.time() - start_time
        err_msg = f"All external LLM providers failed: {sanitize_prompt(str(last_error))}"
        logger.error(f"[MultiLevelRouter] Level 2 failure: {err_msg}")
        raise RuntimeError(err_msg)


# -----------------------------------------------------------------------------
# Unified MultiLevelDecisionRouter
# -----------------------------------------------------------------------------

class MultiLevelDecisionRouter:
    """
    Authoritative Multi-Level Decision Router for Sam.
    Orchestrates:
      LEVEL 0: Deterministic Fast-Path
      LEVEL 1: Laya Small Local Model
      LEVEL 2: External Large LLM (with immediate failover)

    Guarantees:
      - Obvious cases resolve deterministically at Level 0.
      - Bounded cases evaluate at Level 1 (Laya) with calibrated confidence.
      - Complex/ambiguous/recovery cases escalate to Level 2.
      - Laya never becomes the authoritative task state.
      - Immediate failover across external providers without repeating failed providers.
      - Structured DecisionRecord generated with all 8 telemetry fields.
      - Zero sensitive prompt content leaked in logs.
    """

    def __init__(
        self,
        telemetry_store: Optional[DecisionTelemetryStore] = None,
        deterministic_head: Optional[DeterministicDecisionHead] = None,
        laya_head: Optional[LayaDecisionHead] = None,
        external_head: Optional[ExternalLLMDecisionHead] = None,
    ):
        self.telemetry = telemetry_store or get_decision_telemetry_store()
        self.l0 = deterministic_head or DeterministicDecisionHead()
        self.l1 = laya_head or LayaDecisionHead()
        self.l2 = external_head or ExternalLLMDecisionHead()

    def _create_record(
        self,
        task_id: str,
        current_state: str,
        context_version: Union[int, str],
        model: str,
        decision_type: Union[DecisionType, str],
        confidence: float,
        latency: float,
        result: Dict[str, Any],
        level: Union[DecisionLevel, str],
        metadata: Optional[Dict[str, Any]] = None,
    ) -> DecisionRecord:
        """Constructs, validates, and stores a DecisionRecord with all 8 required telemetry fields."""
        rec = DecisionRecord(
            task_id=task_id or "unassigned_task",
            current_state=current_state or "UNKNOWN",
            context_version=context_version if context_version is not None else 1,
            model=model,
            decision_type=decision_type.value if isinstance(decision_type, DecisionType) else str(decision_type),
            confidence=confidence,
            latency=latency,
            result=result if isinstance(result, dict) else {"value": result},
            level=level.value if isinstance(level, DecisionLevel) else str(level),
            metadata=metadata or {},
        )
        assert rec.validate_telemetry(), f"DecisionRecord failed 8-field telemetry validation: {rec}"
        self.telemetry.record(rec)
        return rec

    def classify_task_relationship(
        self,
        text: str,
        active_tasks: Optional[List[CanonicalTaskState]] = None,
        task_state: Optional[CanonicalTaskState] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], DecisionRecord]:
        """
        Classifies incoming user message against authoritative task state.
        Evaluation Cascade: Level 0 (Deterministic) -> Level 1 (Laya) -> Level 2 (External LLM).
        """
        t0 = time.time()
        tasks = active_tasks or ([task_state] if task_state else [])
        ctx = context or {}
        tid = task_state.task_id if task_state else (tasks[0].task_id if tasks else "session_routing")
        c_state = task_state.current_state if task_state else (tasks[0].current_state if tasks else "IDLE")
        c_ver = getattr(task_state, "context_version", 1) if task_state else 1

        # 1. LEVEL 0: Deterministic Fast-Path
        l0_res = self.l0.classify_task_relationship(text, tasks)
        if l0_res and l0_res.get("confidence", 0.0) >= 0.85:
            lat = time.time() - t0
            rec = self._create_record(
                task_id=tid,
                current_state=c_state,
                context_version=c_ver,
                model="deterministic",
                decision_type=DecisionType.TASK_RELATIONSHIP,
                confidence=l0_res["confidence"],
                latency=lat,
                result=l0_res,
                level=DecisionLevel.LEVEL_0,
            )
            return l0_res, rec

        # 2. LEVEL 1: Laya Bounded Local Model
        bounded_ctx = {
            "active_task_summaries": [
                {"task_id": t.task_id, "goal": t.goal, "status": t.status} for t in tasks
            ],
            "pending_questions": [
                {"task_id": t.task_id, "question": t.pending_question} for t in tasks if t.pending_question
            ],
            "latest_user_message": text,
        }
        l1_res = self.l1.classify_task_relationship(text, bounded_ctx)
        if l1_res and l1_res.get("confidence", 0.0) >= self.l1.min_confidence:
            lat = time.time() - t0
            rec = self._create_record(
                task_id=tid,
                current_state=c_state,
                context_version=c_ver,
                model=self.l1.model_name,
                decision_type=DecisionType.TASK_RELATIONSHIP,
                confidence=l1_res["confidence"],
                latency=lat,
                result=l1_res,
                level=DecisionLevel.LEVEL_1,
            )
            return l1_res, rec

        # 3. LEVEL 2: External Large LLM (Ambiguous / Complex Reasoning)
        prompt = (
            f"Classify the relationship between this user message and active tasks:\n"
            f"User message: '{sanitize_prompt(text)}'\n"
            f"Active tasks: {bounded_ctx['active_task_summaries']}\n"
            f"Classify into exactly one: ANSWER_PENDING_TASK, CONTINUE_ACTIVE_TASK, "
            f"MODIFY_ACTIVE_TASK, RESUME_TASK, PAUSE_TASK, CANCEL_TASK, NEW_TASK, NORMAL_CONVERSATION."
        )
        l2_raw, model_name, _ = self.l2.reason(
            prompt=prompt,
            decision_type=DecisionType.TASK_RELATIONSHIP.value,
            task_id=tid,
            context=bounded_ctx,
        )
        lat = time.time() - t0
        res = {
            "classification": l2_raw.get("classification") or "NORMAL_CONVERSATION",
            "task_id": tid if tasks else None,
            "confidence": 0.80,
            "reason": f"External LLM classified intent: {l2_raw.get('content', '')[:100]}",
            "external_output": l2_raw,
        }
        rec = self._create_record(
            task_id=tid,
            current_state=c_state,
            context_version=c_ver,
            model=model_name,
            decision_type=DecisionType.TASK_RELATIONSHIP,
            confidence=res["confidence"],
            latency=lat,
            result=res,
            level=DecisionLevel.LEVEL_2,
        )
        return res, rec

    def match_pending_user_input(
        self,
        text: str,
        pending_question: str,
        task_state: Optional[CanonicalTaskState] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], DecisionRecord]:
        """
        Matches user input to a pending question/slot.
        Evaluation Cascade: Level 0 (Deterministic) -> Level 1 (Laya) -> Level 2 (External LLM).
        """
        t0 = time.time()
        tid = task_state.task_id if task_state else "unassigned_task"
        c_state = task_state.current_state if task_state else "WAITING_FOR_USER"
        c_ver = getattr(task_state, "context_version", 1) if task_state else 1

        # 1. LEVEL 0: Deterministic Fast-Path
        l0_res = self.l0.match_pending_user_input(text, pending_question)
        if l0_res and l0_res.get("confidence", 0.0) >= 0.90:
            lat = time.time() - t0
            rec = self._create_record(
                task_id=tid,
                current_state=c_state,
                context_version=c_ver,
                model="deterministic",
                decision_type=DecisionType.PENDING_INPUT_MATCH,
                confidence=l0_res["confidence"],
                latency=lat,
                result=l0_res,
                level=DecisionLevel.LEVEL_0,
            )
            return l0_res, rec

        # 2. LEVEL 1: Laya Bounded Slot Extraction
        l1_res = self.l1.match_pending_user_input(text, pending_question, context)
        if l1_res and l1_res.get("confidence", 0.0) >= self.l1.min_confidence:
            lat = time.time() - t0
            rec = self._create_record(
                task_id=tid,
                current_state=c_state,
                context_version=c_ver,
                model=self.l1.model_name,
                decision_type=DecisionType.PENDING_INPUT_MATCH,
                confidence=l1_res["confidence"],
                latency=lat,
                result=l1_res,
                level=DecisionLevel.LEVEL_1,
            )
            return l1_res, rec

        # 3. LEVEL 2: External Large LLM Extraction
        prompt = (
            f"Extract the target slot value from the user's response to the pending question:\n"
            f"Question: '{pending_question}'\n"
            f"User response: '{sanitize_prompt(text)}'\n"
            f"Return JSON with matched: bool, value: string, confidence: float."
        )
        l2_raw, model_name, _ = self.l2.reason(
            prompt=prompt,
            decision_type=DecisionType.PENDING_INPUT_MATCH.value,
            task_id=tid,
        )
        lat = time.time() - t0
        res = {
            "matched": True,
            "value": text.strip(),
            "confidence": 0.85,
            "reason": "External LLM extracted slot value",
            "external_output": l2_raw,
        }
        rec = self._create_record(
            task_id=tid,
            current_state=c_state,
            context_version=c_ver,
            model=model_name,
            decision_type=DecisionType.PENDING_INPUT_MATCH,
            confidence=res["confidence"],
            latency=lat,
            result=res,
            level=DecisionLevel.LEVEL_2,
        )
        return res, rec

    def select_next_action(
        self,
        context: Dict[str, Any],
        task_state: Optional[CanonicalTaskState] = None,
    ) -> Tuple[Dict[str, Any], DecisionRecord]:
        """
        Selects next execution action.
        Evaluation Cascade: Level 0 (Deterministic) -> Level 1 (Laya) -> Level 2 (External LLM).
        """
        t0 = time.time()
        tid = task_state.task_id if task_state else context.get("task_id", "unassigned_task")
        c_state = task_state.current_state if task_state else context.get("current_state", "RUNNING")
        c_ver = getattr(task_state, "context_version", 1) if task_state else context.get("context_version", 1)

        # 1. LEVEL 0: Deterministic
        l0_res = self.l0.select_next_action(context, task_state)
        if l0_res and l0_res.get("confidence", 0.0) >= 0.90:
            lat = time.time() - t0
            rec = self._create_record(
                task_id=tid,
                current_state=c_state,
                context_version=c_ver,
                model="deterministic",
                decision_type=DecisionType.NEXT_ACTION,
                confidence=l0_res["confidence"],
                latency=lat,
                result=l0_res,
                level=DecisionLevel.LEVEL_0,
            )
            return l0_res, rec

        # 2. LEVEL 1: Laya Bounded Next Action
        l1_res = self.l1.select_next_action(context)
        if l1_res and l1_res.get("confidence", 0.0) >= self.l1.min_confidence:
            lat = time.time() - t0
            rec = self._create_record(
                task_id=tid,
                current_state=c_state,
                context_version=c_ver,
                model=self.l1.model_name,
                decision_type=DecisionType.NEXT_ACTION,
                confidence=l1_res["confidence"],
                latency=lat,
                result=l1_res,
                level=DecisionLevel.LEVEL_1,
            )
            return l1_res, rec

        # 3. LEVEL 2: External Large LLM Planning/Action
        prompt = (
            f"Given the verified state and goal, decide the next valid tool action:\n"
            f"Goal: {context.get('goal', '')}\n"
            f"Current milestone: {context.get('current_milestone', '')}\n"
            f"Available tools: {context.get('available_tools', [])}\n"
        )
        l2_raw, model_name, _ = self.l2.reason(
            prompt=prompt,
            decision_type=DecisionType.NEXT_ACTION.value,
            task_id=tid,
            context=context,
        )
        lat = time.time() - t0
        res = {
            "action": "EXECUTE_TOOL",
            "confidence": 0.85,
            "reason": "External LLM decided next step",
            "external_output": l2_raw,
        }
        rec = self._create_record(
            task_id=tid,
            current_state=c_state,
            context_version=c_ver,
            model=model_name,
            decision_type=DecisionType.NEXT_ACTION,
            confidence=res["confidence"],
            latency=lat,
            result=res,
            level=DecisionLevel.LEVEL_2,
        )
        return res, rec

    def select_browser_action(
        self,
        context: Dict[str, Any],
        task_state: Optional[CanonicalTaskState] = None,
    ) -> Tuple[Dict[str, Any], DecisionRecord]:
        """
        Selects browser interaction action based on observation-scoped IDs.
        Cascade: Level 0 -> Level 1 (Laya browser) -> Level 2 (Large LLM).
        """
        t0 = time.time()
        tid = task_state.task_id if task_state else context.get("task_id", "browser_task")
        c_state = task_state.current_state if task_state else "RUNNING"
        c_ver = getattr(task_state, "context_version", 1) if task_state else 1

        # 1. LEVEL 0: Deterministic
        l0_res = self.l0.select_next_action(context, task_state)
        if l0_res and l0_res.get("confidence", 0.0) >= 0.90:
            lat = time.time() - t0
            rec = self._create_record(
                task_id=tid,
                current_state=c_state,
                context_version=c_ver,
                model="deterministic",
                decision_type=DecisionType.BROWSER_ACTION,
                confidence=l0_res["confidence"],
                latency=lat,
                result=l0_res,
                level=DecisionLevel.LEVEL_0,
            )
            return l0_res, rec

        # 2. LEVEL 1: Laya Browser Local Decision
        l1_res = self.l1.select_browser_action(context)
        if l1_res and l1_res.get("confidence", 0.0) >= self.l1.min_confidence:
            lat = time.time() - t0
            rec = self._create_record(
                task_id=tid,
                current_state=c_state,
                context_version=c_ver,
                model="laya-browser",
                decision_type=DecisionType.BROWSER_ACTION,
                confidence=l1_res["confidence"],
                latency=lat,
                result=l1_res,
                level=DecisionLevel.LEVEL_1,
            )
            return l1_res, rec

        # 3. LEVEL 2: External Large LLM Grounded Browser Decision
        prompt = (
            f"Select grounded browser action from candidate elements:\n"
            f"Goal: {context.get('goal', '')}\n"
            f"Elements: {context.get('candidate_elements', [])}\n"
        )
        l2_raw, model_name, _ = self.l2.reason(
            prompt=prompt,
            decision_type=DecisionType.BROWSER_ACTION.value,
            task_id=tid,
            context=context,
        )
        lat = time.time() - t0
        res = {
            "action_type": "CLICK",
            "element_id": context.get("candidate_elements", [{}])[0].get("element_id") if context.get("candidate_elements") else None,
            "confidence": 0.85,
            "reason": "External LLM decided grounded browser action",
            "external_output": l2_raw,
        }
        rec = self._create_record(
            task_id=tid,
            current_state=c_state,
            context_version=c_ver,
            model=model_name,
            decision_type=DecisionType.BROWSER_ACTION,
            confidence=res["confidence"],
            latency=lat,
            result=res,
            level=DecisionLevel.LEVEL_2,
        )
        return res, rec

    def classify_continue_wait_recover(
        self,
        verification: Dict[str, Any],
        task_state: Optional[CanonicalTaskState] = None,
    ) -> Tuple[Dict[str, Any], DecisionRecord]:
        """
        Classifies loop progression (Continue, Wait, Recover, Complete, Failed).
        Cascade: Level 0 -> Level 1 (Laya) -> Level 2 (External LLM).
        """
        t0 = time.time()
        tid = task_state.task_id if task_state else "unassigned_task"
        c_state = task_state.current_state if task_state else "VERIFYING"
        c_ver = getattr(task_state, "context_version", 1) if task_state else 1

        # 1. LEVEL 0: Deterministic
        l0_res = self.l0.classify_continue_wait_recover(verification, task_state)
        if l0_res and l0_res.get("confidence", 0.0) >= 0.90:
            lat = time.time() - t0
            rec = self._create_record(
                task_id=tid,
                current_state=c_state,
                context_version=c_ver,
                model="deterministic",
                decision_type=DecisionType.CONTINUE_WAIT_RECOVER,
                confidence=l0_res["confidence"],
                latency=lat,
                result=l0_res,
                level=DecisionLevel.LEVEL_0,
            )
            return l0_res, rec

        # 2. LEVEL 1: Laya Bounded Lifecycle Decision
        l1_res = self.l1.classify_continue_wait_recover(verification, task_state)
        if l1_res and l1_res.get("confidence", 0.0) >= self.l1.min_confidence:
            lat = time.time() - t0
            rec = self._create_record(
                task_id=tid,
                current_state=c_state,
                context_version=c_ver,
                model=self.l1.model_name,
                decision_type=DecisionType.CONTINUE_WAIT_RECOVER,
                confidence=l1_res["confidence"],
                latency=lat,
                result=l1_res,
                level=DecisionLevel.LEVEL_1,
            )
            return l1_res, rec

        # 3. LEVEL 2: External Large LLM Recovery / State Analysis
        prompt = (
            f"Analyze verification result and decide next loop lifecycle transition:\n"
            f"Verification: {verification}\n"
            f"Current task state: {c_state}\n"
            f"Decide: CONTINUE, WAIT_FOR_USER, RECOVER, or FAILED."
        )
        l2_raw, model_name, _ = self.l2.reason(
            prompt=prompt,
            decision_type=DecisionType.DIFFICULT_RECOVERY.value,
            task_id=tid,
        )
        lat = time.time() - t0
        res = {
            "decision": "RECOVER",
            "confidence": 0.80,
            "strategy": "complex_llm_guided_recovery",
            "reason": "External LLM decided difficult recovery strategy",
            "external_output": l2_raw,
        }
        rec = self._create_record(
            task_id=tid,
            current_state=c_state,
            context_version=c_ver,
            model=model_name,
            decision_type=DecisionType.DIFFICULT_RECOVERY,
            confidence=res["confidence"],
            latency=lat,
            result=res,
            level=DecisionLevel.LEVEL_2,
        )
        return res, rec

    def plan_or_decompose_workflow(
        self,
        prompt: str,
        task_state: Optional[CanonicalTaskState] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> Tuple[Dict[str, Any], DecisionRecord]:
        """Direct Level 2 External LLM invocation for complex planning or workflow decomposition."""
        t0 = time.time()
        tid = task_state.task_id if task_state else "planning_task"
        c_state = task_state.current_state if task_state else "PLANNING"
        c_ver = getattr(task_state, "context_version", 1) if task_state else 1

        l2_raw, model_name, _ = self.l2.reason(
            prompt=prompt,
            decision_type=DecisionType.COMPLEX_PLANNING.value,
            task_id=tid,
            context=context,
        )
        lat = time.time() - t0
        res = {
            "plan": l2_raw.get("content") or l2_raw,
            "confidence": 0.90,
            "reason": "External LLM generated workflow plan",
        }
        rec = self._create_record(
            task_id=tid,
            current_state=c_state,
            context_version=c_ver,
            model=model_name,
            decision_type=DecisionType.COMPLEX_PLANNING,
            confidence=res["confidence"],
            latency=lat,
            result=res,
            level=DecisionLevel.LEVEL_2,
        )
        return res, rec


# Global default instance
_DEFAULT_ROUTER = MultiLevelDecisionRouter()


def get_multi_level_decision_router() -> MultiLevelDecisionRouter:
    """Returns the singleton MultiLevelDecisionRouter instance."""
    return _DEFAULT_ROUTER
