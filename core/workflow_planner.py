"""
WorkflowPlanner — Deterministic workflow compiler for compound voice commands.

Converts a single user utterance into a structured list of workflow steps with:
- Typed actions resolved via IntentRouter and RuleEngine (NO LLM calls)
- Static dependency graph (OPEN_APP → BROWSER_SEARCH, etc.)
- Immutable step_ids assigned at compile time

Design constraints:
- Fully deterministic: no probabilistic inference, no Gemini calls
- Static dependencies: only hard-coded rules, no dynamic reasoning
- Step identity is immutable after creation
"""

import re
from typing import Optional

from logs.logger import logger


# ---------------------------------------------------------------------------
# Connector patterns — ordered longest-first to avoid partial matches
# (e.g. "and then" must be matched before "and")
# ---------------------------------------------------------------------------

_CONNECTOR_PATTERN = re.compile(
    r'\s+and\s+then\s+|'    # "and then"
    r'\s+followed\s+by\s+|' # "followed by"
    r'\s+then\s+|'          # "then"
    r'\s+and\s+|'           # "and"
    r'\s*,\s*',             # comma
    re.IGNORECASE
)

# Step types that represent browser-dependent operations
_BROWSER_DEPENDENT_TYPES = {"BROWSER_SEARCH", "BROWSER_OPEN"}

# Step types that represent browser app launches
_BROWSER_APP_KEYS = {"chrome"}


def _split_on_connectors(text: str) -> list[str]:
    """
    Split compound text on chaining connectors.
    Returns a list of stripped, non-empty sub-command strings.
    Single commands (no connectors) return a 1-element list.
    """
    if not text or not text.strip():
        return []

    parts = _CONNECTOR_PATTERN.split(text.strip())
    result = [p.strip() for p in parts if p and p.strip()]
    return result


def _resolve_step(text: str) -> dict:
    """
    Resolve a single sub-command text into a typed step dict.

    Resolution order:
    1. IntentRouter (OPEN_APP, SYSTEM_ACTION)
    2. RuleEngine (browser_search, browser_open, whatsapp_send, etc.)
    3. GEMINI_FALLBACK (unresolved — planner does NOT call Gemini)

    Returns a partial step dict with type, params, and source_text.
    """
    from core.intent_router import route_intent
    from orchestration.fast_path.rule_engine import RuleEngine

    # 1. IntentRouter — fast direct matching
    direct = route_intent(text)
    if direct:
        step_type = direct["type"]  # "OPEN_APP" or "SYSTEM_ACTION"
        params = {k: v for k, v in direct.items() if k not in ("type", "confidence")}
        logger.debug(f"[WorkflowPlanner] Resolved via IntentRouter: '{text}' → {step_type}")
        return {
            "type": step_type,
            "params": params,
            "source_text": text,
            "_resolved_intent": direct,  # carry original for executor
        }

    # 2. RuleEngine — pattern-based matching
    engine = RuleEngine()
    rule_result = engine.match(text)
    if rule_result:
        # Map RuleEngine action names to workflow step types
        action = rule_result.action
        step_type = _map_action_to_step_type(action)
        logger.debug(f"[WorkflowPlanner] Resolved via RuleEngine: '{text}' → {step_type} (action={action})")
        return {
            "type": step_type,
            "params": dict(rule_result.parameters),
            "source_text": text,
            "_resolved_result": rule_result,  # carry original IntentResult
        }

    # 3. Fallback — mark for Gemini resolution at execution time
    logger.debug(f"[WorkflowPlanner] Unresolved locally: '{text}' → GEMINI_FALLBACK")
    return {
        "type": "GEMINI_FALLBACK",
        "params": {},
        "source_text": text,
    }


def _map_action_to_step_type(action: str) -> str:
    """Map RuleEngine action names to canonical workflow step types."""
    mapping = {
        "open_app": "OPEN_APP",
        "close_app": "CLOSE_APP",
        "browser_open": "BROWSER_OPEN",
        "browser_search": "BROWSER_SEARCH",
        "browser_play": "BROWSER_PLAY",
        "movie_search": "MOVIE_SEARCH",
        "bus_search": "BUS_SEARCH",
        "website_search": "WEBSITE_SEARCH",
        "browser_intent": "BROWSER_INTENT",
        "whatsapp_send": "WHATSAPP_SEND",
        "terminal_run": "TERMINAL_RUN",
        "spotify_search": "SPOTIFY_SEARCH",
        "spotify_play": "SPOTIFY_PLAY",
        "memory_store": "MEMORY_STORE",
        "memory_recall": "MEMORY_RECALL",
        "memory_forget": "MEMORY_FORGET",
        "screen_analyze": "SCREEN_ANALYZE",
        "describe_screen": "DESCRIBE_SCREEN",
        "screen_summary": "SCREEN_SUMMARY",
        "screen_error_analysis": "SCREEN_ERROR_ANALYSIS",
        "click_element": "CLICK_ELEMENT",
        "input_text": "INPUT_TEXT",
    }
    # Handle RuleEngine open_xxx actions (e.g. open_chrome → OPEN_APP)
    if action.startswith("open_") and action != "open_app":
        return "OPEN_APP"
    return mapping.get(action, "GEMINI_FALLBACK")


def _build_dependencies(steps: list[dict]) -> None:
    """
    Assign static dependency edges to steps based on hard-coded rules.

    Rules (deterministic, no dynamic reasoning):
    - BROWSER_SEARCH / BROWSER_OPEN depends on the most recent preceding OPEN_APP:chrome step
    - SPOTIFY_SEARCH depends on the most recent preceding OPEN_APP:spotify step
    - SPOTIFY_PLAY depends on the preceding SPOTIFY_SEARCH step, or OPEN_APP:spotify
    - All other steps have depends_on = [] (independent)

    Mutates the steps in-place by setting 'depends_on'.
    """
    last_browser_app_step_id: Optional[int] = None
    last_spotify_app_step_id: Optional[int] = None
    last_spotify_search_step_id: Optional[int] = None

    for step in steps:
        step_type = step["type"]
        step_id = step["step_id"]

        # Track app launches
        if step_type == "OPEN_APP":
            app_key = step["params"].get("app", "") or step["params"].get("target", "")
            if app_key in _BROWSER_APP_KEYS:
                last_browser_app_step_id = step_id
            elif app_key == "spotify":
                last_spotify_app_step_id = step_id
            step["depends_on"] = []

        elif step_type in _BROWSER_DEPENDENT_TYPES:
            # Browser operations depend on most recent browser app launch
            if last_browser_app_step_id is not None:
                step["depends_on"] = [last_browser_app_step_id]
                logger.debug(
                    f"[WorkflowPlanner] Step {step_id} ({step_type}) depends on step {last_browser_app_step_id} (browser launch)"
                )
            else:
                step["depends_on"] = []

        elif step_type == "SPOTIFY_SEARCH":
            if last_spotify_app_step_id is not None:
                step["depends_on"] = [last_spotify_app_step_id]
                logger.debug(
                    f"[WorkflowPlanner] Step {step_id} (SPOTIFY_SEARCH) depends on step {last_spotify_app_step_id} (spotify launch)"
                )
            else:
                step["depends_on"] = []
            last_spotify_search_step_id = step_id

        elif step_type == "SPOTIFY_PLAY":
            if last_spotify_search_step_id is not None:
                step["depends_on"] = [last_spotify_search_step_id]
                logger.debug(
                    f"[WorkflowPlanner] Step {step_id} (SPOTIFY_PLAY) depends on step {last_spotify_search_step_id} (spotify search)"
                )
            elif last_spotify_app_step_id is not None:
                step["depends_on"] = [last_spotify_app_step_id]
                logger.debug(
                    f"[WorkflowPlanner] Step {step_id} (SPOTIFY_PLAY) depends on step {last_spotify_app_step_id} (spotify launch)"
                )
            else:
                step["depends_on"] = []
        else:
            step["depends_on"] = []


def _assign_output_keys(steps: list[dict]) -> None:
    """
    Assign output_key to steps that produce consumable context.

    Rules (static):
    - OPEN_APP → output_key = "app_{name}"
    - BROWSER_SEARCH → output_key = "search_result"
    - SPOTIFY_SEARCH → output_key = "spotify_search_result"
    - All others → output_key = None
    """
    for step in steps:
        step_type = step["type"]
        if step_type == "OPEN_APP":
            app_name = step["params"].get("app", "") or step["params"].get("target", "")
            step["output_key"] = f"app_{app_name}" if app_name else None
        elif step_type == "BROWSER_SEARCH":
            step["output_key"] = "search_result"
        elif step_type == "SPOTIFY_SEARCH":
            step["output_key"] = "spotify_search_result"
        else:
            step["output_key"] = None


def build_workflow(text: str) -> list[dict]:
    """
    Compile a user utterance into a structured workflow plan.

    This is a DETERMINISTIC compiler:
    - No LLM calls
    - No probabilistic ordering
    - No semantic inference beyond rule matching
    - Step IDs are immutable after creation

    Args:
        text: Raw transcribed voice command.

    Returns:
        List of step dicts, each containing:
        - step_id (int, unique, immutable)
        - type (str)
        - params (dict)
        - depends_on (list[int])
        - output_key (str | None)
        - source_text (str)
        - status ("PENDING")
    """
    if not text or not text.strip():
        logger.debug("[WorkflowPlanner] Empty input — returning empty workflow.")
        return []

    # 1. Split on connectors
    segments = _split_on_connectors(text)
    if not segments:
        return []

    logger.info(f"[WorkflowPlanner] Split '{text}' into {len(segments)} segment(s): {segments}")

    # 2. Resolve each segment into a typed step
    steps = []
    for idx, segment in enumerate(segments, start=1):
        step = _resolve_step(segment)
        step["step_id"] = idx
        step["status"] = "PENDING"
        steps.append(step)

    # 3. Build static dependency graph
    _build_dependencies(steps)

    # 4. Assign output keys
    _assign_output_keys(steps)

    # Log the compiled workflow
    for step in steps:
        logger.info(
            f"[WorkflowPlanner] Step {step['step_id']}: "
            f"type={step['type']}, depends_on={step['depends_on']}, "
            f"output_key={step['output_key']}, source='{step['source_text']}'"
        )

    return steps
