"""
Planner implementation for Sam V2.

Uses ModelResourceManager with ModelRole.HEAVY_LOCAL (Qwen2.5-VL-7B-int4)
to perform structured, declarative multi-task decomposition without
directly executing tools or scheduler actions.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import Optional, Dict, Any, List, TYPE_CHECKING

from orchestration.planning.interfaces import IPlanner
from contracts.planner import PlannedTask, PlannerOutput
from orchestration.planning.validator import PlanValidator, PlanValidationError
from interaction.sessions.context import SessionContext, TurnContext
from execution.tools.registry import ToolRegistry
from contracts.agents.planning import PlanProposalContract
if TYPE_CHECKING:
    from providers.resource_manager.interfaces import IModelResourceManager
    from agents.planner_agent import PydanticAIPlannerAgent, PlannerContext

logger = logging.getLogger("SAM.V2.Planner")

def _extract_bus_search_args(text: str) -> Dict[str, Any]:
    """Extract normalized origin, destination, travel date, platform, and availability constraints for bus search."""
    from capabilities.browser.date_normalizer import extract_and_normalize_date_from_text
    from capabilities.browser.url_normalizer import KNOWN_WEBSITES, extract_explicit_source_site, site_to_required_domain

    site = extract_explicit_source_site(text) or ""
    if not site:
        m_plat = re.search(r"\b(?:open|on|in|via|using)\s+(abhibus|redbus|makemytrip|ixigo)\b", text, re.IGNORECASE)
        if m_plat:
            site = m_plat.group(1).lower()
    if not site:
        m_site_bare = re.search(r"\b(abhibus|redbus|makemytrip|ixigo)\b", text, re.IGNORECASE)
        if m_site_bare:
            site = m_site_bare.group(1).lower()
    if not site:
        site = "abhibus"

    origin = ""
    destination = ""
    m_route = re.search(
        r"\bfrom\s+([A-Za-z][A-Za-z ]{1,25}?)\s+to\s+([A-Za-z][A-Za-z ]{1,25}?)(?:\s+(?:on|for|departing|between|tomorrow|today|next|in|via|using)\b|$|[.,!?])",
        text,
        re.IGNORECASE,
    )
    if m_route:
        origin = m_route.group(1).strip().title()
        destination = m_route.group(2).strip().title()
    norm_date = extract_and_normalize_date_from_text(text) or "tomorrow"
    target_url = KNOWN_WEBSITES.get(site.lower(), "")
    req_dom = site_to_required_domain(site)
    return {
        "goal": text.strip(),
        "origin": origin,
        "destination": destination,
        "date": norm_date,
        "site": site,
        "platform": site,
        **({"url": target_url} if target_url else {}),
        "operation": "availability_search",
        "variables": {
            "site": site,
            "platform": site,
            **({"url": target_url} if target_url else {}),
            **({"origin": origin} if origin else {}),
            **({"destination": destination} if destination else {}),
            "date": norm_date,
            "travel_date": norm_date,
            "operation": "availability_search",
        },
        "constraints": {
            "deliverables": ["filtered_options"],
            "no_booking": True,
            "prohibitions": ["availability search only; do not book"],
            **({"required_domains": [req_dom]} if req_dom else {}),
        },
    }


FAST_ACTION_PATTERNS = [
    (r"^(?:open|show|list|inspect)\s+(?:the\s+)?(?:my\s+)?project(?:\s+(?:folder|directory))?$", "files.list", {"directory_path": "."}),
    (r"^(?:list\s+(?:the\s+)?files|dir|ls)(?:\s+(?:in|at)\s+(.+))?$", "files.list", lambda m: {"directory_path": ("." if m.group(1) and "project" in m.group(1).lower() else (m.group(1).strip() if m.group(1) else "."))}),
    (r"^(?:read|show|cat|inspect)\s+(?:the\s+)?file\s+(.+)$", "files.read", lambda m: {"file_path": m.group(1).strip().strip("'\"")}),
    (r"^(?:create|make)\s+(?:a\s+)?file\s+(?:named\s+|called\s+)?([^\s,]+)(?:\s+with\s+content\s+(.+))?$", "files.create", lambda m: {"file_path": m.group(1).strip().strip("'\""), **({"content": m.group(2).strip()} if m.group(2) else {})}),
    (r"^(?:write|save)\s+[\"'](.+?)[\"']\s+to\s+(?:file\s+)?([^\s]+)$", "files.write", lambda m: {"file_path": m.group(2).strip().strip("'\""), "content": m.group(1)}),
    (r"^(?:delete|remove)\s+(?:the\s+)?file\s+([^\s]+)$", "files.delete", lambda m: {"path": m.group(1).strip().strip("'\"")}),
    (r"^(?:move|rename)\s+(?:the\s+)?file\s+([^\s]+)\s+to\s+([^\s]+)$", "files.move", lambda m: {"source_path": m.group(1).strip().strip("'\""), "destination_path": m.group(2).strip().strip("'\"")}),
    (r"^(?:open|launch|start)\s+spotify$", "desktop.open_app", {"app_name": "spotify"}),
    (r"^(?:what\s+(?:song|track)\s+is\s+(?:currently\s+)?playing(?:\s+on\s+spotify)?|which\s+(?:song|track)\s+is\s+(?:currently\s+)?playing(?:\s+on\s+spotify)?|what(?:'s|\s+is)\s+(?:currently\s+)?playing(?:\s+on\s+spotify)?)$", "spotify.shortcut", {"shortcut": "current_track"}),
    (r"^(?:pause|stop)\s+(?:spotify|music|the\s+song|the\s+track|it)$", "spotify.shortcut", {"shortcut": "pause"}),
    (r"^(?:resume|unpause)\s+(?:spotify|music|the\s+song|the\s+track|it)$", "spotify.shortcut", {"shortcut": "resume"}),
    (r"^(?:next|skip)\s+(?:song|track|music|it)$", "spotify.shortcut", {"shortcut": "next_track"}),
    (r"^(?:previous|prev)\s+(?:song|track|music|it)$", "spotify.shortcut", {"shortcut": "previous_track"}),
    (r"^(?:restart)\s+(?:song|track|music|it)$", "spotify.shortcut", {"shortcut": "restart"}),
    (r"^(?:open|launch|start)\s+spotify\s+(?:and|then|\,)\s+(?:play|listen\s+to)\s+(.+)$", "spotify.play", lambda m: {"query": re.sub(r'^(?:the\s+)?(?:song\s+)?', '', m.group(1).strip(), flags=re.IGNORECASE).strip()}),
    (r"^(?:play|listen\s+to)\s+(.+?)\s+(?:on|in)\s+spotify$", "spotify.play", lambda m: {"query": m.group(1).strip()}),
    (r"^(?:play|listen\s+to)\s+(?:the\s+song\s+|songs?\s+by\s+)?(.+?)$", "spotify.play", lambda m: {"query": re.sub(r'^(?:the\s+)?(?:song\s+)?', '', m.group(1).strip(), flags=re.IGNORECASE).strip() if m.group(1).strip().lower() not in ("spotify", "music", "the music", "songs", "some songs", "result", "the first result", "first result") else ""}),
    (r"^(?:play\s+spotify|play\s+music)$", "spotify.play", {}),
    (r"^.*\b(?:bus|buses)\b.*\bfrom\s+[A-Za-z][A-Za-z\s]*\s+to\s+[A-Za-z][A-Za-z\s]*.*$", "browser.perform_web_task", lambda m: _extract_bus_search_args(m.group(0))),
    (r"^(?:open|launch|start)\s+(?:google\s+chrome|chrome)$", "browser.open", {"url": "about:blank"}),
    (r"^(?:open|launch|start)\s+(?:the\s+)?(?:web\s+)?browser$", "browser.open", {"url": "https://www.google.com"}),
    (r"^(?:browse(?:\s+to)?|go\s+to|navigate\s+to)\s+(.+)$", "browser.open", lambda m: {"url": ((lambda r: r["url"] if r else m.group(1).strip())(__import__("capabilities.browser.url_normalizer", fromlist=["resolve_navigation_target"]).resolve_navigation_target(m.group(1))) or m.group(1).strip())}),
    (r"^(?:open|launch|start)\s+(https?://\S+|www\.\S+|[a-z0-9-]+(?:\.[a-z0-9-]+){1,3}(?:/\S*)?|.+?\s+(?:in|on|via|using)\s+(?:the\s+)?(?:(?:google\s+)?chrome|web\s+browser|browser|edge|msedge))$", "browser.open", lambda m: {"url": (__import__("capabilities.browser.url_normalizer", fromlist=["resolve_navigation_target"]).resolve_navigation_target(m.group(1)) or {"url": m.group(1).strip()})["url"]}),
    (r"^(?:using|on|in|via)\s+[a-z0-9.-]+\s*,\s*(?:please\s+)?(?:search|look\s+up)\s+.+$", "browser.perform_web_task", lambda m: {"goal": m.group(0).strip(), **__import__("capabilities.browser.url_normalizer", fromlist=["extract_browser_search_args"]).extract_browser_search_args(m.group(0))}),
    (r"^(?:search\s+for|find|locate|where\s+is|show\s+me)\s+(?:the\s+|my\s+)?(.+?)\s+(?:project|repo|repository|folder|directory)(?:\s+(?:l(?:oc|co)ation|path))?$", "files.discover_project", lambda m: {"query": m.group(1).strip()}),
    (r"^(?:search|google|look\s+up)\s+.+$", "browser.search", lambda m: __import__("capabilities.browser.url_normalizer", fromlist=["extract_browser_search_args"]).extract_browser_search_args(m.group(0))),
    (r"^(?:(?:check\s+|what\s+is\s+)?(?:the\s+)?weather)(?:\s+(?:in|for|at)\s+(.+))?$", "weather.query", lambda m: {"location": (m.group(1).strip() if m.group(1) else "current location")}),
    (r"^(?:open\s+(?:my\s+)?project\s+in\s+vs\s*code|open\s+vs\s*code|open\s+code)$", "vscode.open_workspace", {"workspace_path": "."}),
    (r"^(?:check\s+)?(?:vs\s*code|vscode)\s+status$", "vscode.get_status", {}),
    (r"^(?:check\s+)?antigravity(?:\s+status)?$", "antigravity.status", {}),
    (r"^(?:run|execute)\s+(?:the\s+)?(?:shell|terminal)\s+command\s+(.+)$", "terminal.execute", lambda m: {"command": m.group(1).strip()}),
    (r"^(?:read|summarize|show|check|get)\s+(?:the\s+|my\s+)?(?:latest|recent|last\s+\d+|unread)\s+(?:whatsapp\s+)?messages?\s+(?:in|from)\s+(?:my\s+)?(?:authorized\s+)?(?:whatsapp\s+)?(?:test\s+)?(?:conversation|chat)?\s*(.*)$", "whatsapp.read_messages", lambda m: {"contact_name": m.group(1).strip(), "limit": 5, "summarize": "summarize" in m.group(0).lower()}),
    (r"^(?:read|summarize|show|check)\s+([A-Za-z0-9_ ]+?)'s\s+(?:latest\s+|recent\s+|last\s+\d+\s+)?(?:whatsapp\s+)?messages?$", "whatsapp.read_messages", lambda m: {"contact_name": m.group(1).strip(), "limit": 5, "summarize": "summarize" in m.group(0).lower()}),
    (r"^(?:read|summarize|show|check)\s+(?:the\s+|my\s+)?(?:latest\s+|recent\s+|unread\s+)?whatsapp\s+messages?\s+(?:from|in|with)\s+(.+)$", "whatsapp.read_messages", lambda m: {"contact_name": m.group(1).strip(), "limit": 5, "summarize": "summarize" in m.group(0).lower()}),
    (r"^(?:read|summarize|show|check)\s+(?:the\s+|my\s+)?(?:latest|recent|unread)\s+(?:whatsapp\s+)?messages?$", "whatsapp.read_messages", lambda m: {"contact_name": "", "limit": 5, "summarize": "summarize" in m.group(0).lower()}),
    (r"^(?:find|search|lookup)\s+(?:contact\s+|whatsapp\s+contact\s+)?((?!.*\b(?:bus|buses|ticket|tickets|train|flight|flights|hotel|hotels|weather|file|files|folder|song|songs|music|track|playlist|album|google|youtube|bing|abhibus|redbus|makemytrip|ixigo)\b)[A-Za-z0-9_\s]+)$", "whatsapp.search_contact", lambda m: {"query": m.group(1).strip()}),
    (r"^(?:send\s+(?:a\s+)?whatsapp\s+message\s+to|send\s+whatsapp\s+to|send\s+(?:a\s+)?message\s+to)\s+([A-Za-z0-9_ ]+?)\s+(?:saying|with\s+text|with\s+message|that|:)\s+(.+)$", "whatsapp.send_message", lambda m: {"contact_name": m.group(1).strip(), "message": m.group(2).strip(), "exact": bool(__import__("capabilities.whatsapp.message_formatter", fromlist=["MessageFormatter"]).MessageFormatter.detect_directives(m.group(0)).get("exact")), "original_goal": m.group(0).strip()}),
    (r"^whatsapp\s+([A-Za-z0-9_ ]+?)\s+(?:saying|with\s+text|with\s+message|:)\s+(.+)$", "whatsapp.send_message", lambda m: {"contact_name": m.group(1).strip(), "message": m.group(2).strip(), "exact": bool(__import__("capabilities.whatsapp.message_formatter", fromlist=["MessageFormatter"]).MessageFormatter.detect_directives(m.group(0)).get("exact")), "original_goal": m.group(0).strip()}),
]


class OfflinePlanningError(PlanValidationError):
    """Typed offline planning failure distinguishing missing-info clarification vs provider unavailability."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "OFFLINE_PLANNING_UNAVAILABLE",
        clarification_question: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.clarification_question = clarification_question


def _detect_offline_missing_parameter_clarification(goal: str) -> Optional[str]:
    """Detects high-confidence supported actions whose required target/parameter is absent."""
    low = re.sub(r"\s+", " ", (goal or "").strip().lower()).rstrip(".!?")
    if re.fullmatch(r"(?:send\s+(?:a\s+)?(?:whatsapp\s+)?message|message\s+someone|send\s+message)", low):
        return "Who would you like to send the message to, and what should the message say?"
    if re.fullmatch(r"(?:send\s+(?:a\s+)?(?:whatsapp\s+)?message\s+to|whatsapp)\s+[a-z0-9_ ]+", low):
        return "What message would you like me to send?"
    if re.fullmatch(r"(?:create|make|write|delete|remove|read)\s+(?:a\s+|the\s+)?file", low):
        return "Which file path should I target?"
    if re.fullmatch(r"(?:find|search\s+for|search)\s+buses?", low):
        return "Which origin and destination cities should I search buses between?"
    m_missing_field = re.fullmatch(
        r"(?:actually[,\s]+)?(?:change|update|modify)\s+(?:the\s+)?(destination|origin|city|recipient|contact|date|time|query|path|file)(?:\s+instead)?",
        low,
    )
    if m_missing_field:
        field_name = m_missing_field.group(1)
        return f"What {field_name} would you like me to change it to?"
    if re.fullmatch(r"(?:actually[,\s]+)?(?:change|update|modify|make)\s+(?:it|that|the\s+\w+)?(?:\s+instead)?", low):
        return "What would you like me to change it to?"
    if re.fullmatch(r"(?:actually[,\s]+)?change\s+destination\s+to\s+[\w ]+\s+instead", low):
        return "Which active task should I apply this destination change to?"
    m_ambig_open = re.fullmatch(r"(?:open|launch|start)\s+([a-z0-9 _.-]+)", low)
    if m_ambig_open:
        target_cand = m_ambig_open.group(1).strip()
        if target_cand and target_cand not in ("chrome", "google chrome", "browser", "web browser", "the browser"):
            try:
                from core.app_resolver import get_app_resolver
                from capabilities.browser.url_normalizer import resolve_navigation_target
                if resolve_navigation_target(target_cand) is None and not get_app_resolver().is_known_app(target_cand):
                    return (
                        f"I'm not sure whether '{target_cand}' is a website or a desktop application. "
                        f"Should I open '{target_cand}' in Chrome?"
                    )
            except Exception:
                pass
    return None


# Canonical planner instructions live in execution/agents/planner_agent.py (PlanProposalContract).



class Planner(IPlanner):
    """
    Intelligent decomposition engine.
    Uses PydanticAIPlannerAgent as the primary typed agent engine, delegating model requests
    through SamGatewayModel to SAM's ModelResourceManager / Gateway.
    """

    def __init__(
        self,
        model_manager: Optional[IModelResourceManager] = None,
        tool_registry: Optional[ToolRegistry] = None,
        validator: Optional[PlanValidator] = None,
        planner_agent: Optional[PydanticAIPlannerAgent] = None,
    ):
        self.model_manager = model_manager
        self.tool_registry = tool_registry
        self.validator = validator or PlanValidator(tool_registry=tool_registry)

        if planner_agent is not None:
            self.planner_agent = planner_agent
        else:
            from agents.planner_agent import PydanticAIPlannerAgent
            from providers.llm.gateway import RoutingRole
            from providers.llm.pydantic_ai_adapter import SamGatewayModel
            gateway_model = SamGatewayModel(model_manager=model_manager, routing_role=RoutingRole.TASK_PLANNING)
            self.planner_agent = PydanticAIPlannerAgent(
                model=gateway_model,
                tool_registry=tool_registry,
            )

    def _safe_tool_catalogue(self, goal: Optional[str]) -> Optional[List[Dict[str, Any]]]:
        fn = getattr(self.planner_agent, "build_tool_catalogue", None)
        if not callable(fn):
            return None
        try:
            import inspect as _inspect
            if goal and "goal" in _inspect.signature(fn).parameters:
                return fn(goal=goal)
        except Exception:
            pass
        return fn()

    def _safe_capability_catalogue(self) -> Optional[List[Dict[str, Any]]]:
        fn = getattr(self.planner_agent, "build_capability_catalogue", None)
        return fn() if callable(fn) else None

    def plan(
        self,
        session_context: SessionContext,
        turn: TurnContext,
        goal: str,
        reasoning_context: Optional[Dict[str, Any]] = None,
        *,
        constraints: Optional[Any] = None,
        variables: Optional[Dict[str, Any]] = None,
    ) -> PlannerOutput:
        """
        Decomposes the goal into a structured PlannerOutput via PydanticAIPlannerAgent.
        Enforces DAG validation and falls back to deterministic heuristic decomposition if offline.
        """
        from agents.planner_agent import PlannerContext

        merged_constraints: Dict[str, Any] = dict(reasoning_context or {})
        constraint_list: List[str] = []
        if isinstance(constraints, dict):
            merged_constraints.update(constraints)
            constraint_list.extend(str(k) for k in constraints.keys())
        elif isinstance(constraints, (list, tuple)):
            constraint_list.extend(str(c) for c in constraints if str(c).strip())
            if constraint_list:
                merged_constraints["constraints"] = list(constraint_list)
                if "privacy_restricted" in constraint_list:
                    merged_constraints["privacy_restricted"] = True
        if variables:
            merged_constraints["variables"] = dict(variables)

        deterministic = self._try_heuristic_plan(goal, session_context.session_id, turn.turn_id, variables=variables)
        if deterministic is not None:
            if constraint_list:
                deterministic.metadata["constraints_preserved"] = list(constraint_list)
            self.validator.validate(deterministic)
            return deterministic

        context = PlannerContext(
            task_id=f"task_{turn.turn_id}",
            goal=goal,
            session_id=session_context.session_id,
            turn_id=turn.turn_id,
            tool_catalogue=self._safe_tool_catalogue(goal),
            capability_catalogue=self._safe_capability_catalogue(),
            constraints=merged_constraints or None,
            privacy_restricted=bool(merged_constraints.get("privacy_restricted", False)),
        )

        try:
            plan_proposal: PlanProposalContract = self.planner_agent.plan_sync(context)
            if plan_proposal.clarification_requirements and not plan_proposal.steps:
                raise OfflinePlanningError(
                    plan_proposal.clarification_requirements,
                    error_code="OFFLINE_CLARIFICATION_REQUIRED",
                    clarification_question=plan_proposal.clarification_requirements,
                )
            planner_output = plan_proposal.to_planner_output()
            # Validate output via authoritative PlanValidator
            self.validator.validate(planner_output)
            return planner_output
        except OfflinePlanningError:
            raise
        except Exception as exc:
            from core.cancellation.token import CancellationError
            if isinstance(exc, CancellationError):
                raise
            logger.warning(
                f"[Planner] PydanticAI plan generation failed: {exc}. Attempting heuristic plan fallback."
            )
            clarification = _detect_offline_missing_parameter_clarification(goal)
            if clarification:
                raise OfflinePlanningError(
                    clarification,
                    error_code="OFFLINE_CLARIFICATION_REQUIRED",
                    clarification_question=clarification,
                ) from exc
            heuristic = self._try_heuristic_plan(goal, session_context.session_id, turn.turn_id, variables=variables)
            if heuristic is not None:
                self.validator.validate(heuristic)
                logger.info("[Planner] Successfully fell back to deterministic heuristic plan.")
                return heuristic
            raise OfflinePlanningError(
                f"Planning failed offline: {exc}",
                error_code="OFFLINE_PLANNING_UNAVAILABLE",
            ) from exc

    def plan_replacement(
        self,
        session_context: SessionContext,
        turn: TurnContext,
        *,
        task_id: str,
        updated_goal: str,
        updated_parameters: Optional[Dict[str, Any]] = None,
        previous_plan: Optional[Dict[str, Any]] = None,
        reconciled_steps: Optional[List[Dict[str, Any]]] = None,
        uncertain_steps: Optional[List[Dict[str, Any]]] = None,
        observations: Optional[List[Dict[str, Any]]] = None,
        remaining_work: Optional[List[Dict[str, Any]]] = None,
        constraints: Optional[Dict[str, Any]] = None,
        cancellation_token: Optional[Any] = None,
    ) -> PlanProposalContract:
        """Generates a replacement PlanProposalContract using PlannerAgent or validated deterministic offline rules."""
        from agents.planner_agent import PlannerContext
        from core.cancellation.token import CancellationError
        from contracts.agents.planning import StepPlanContract

        if cancellation_token is not None and getattr(cancellation_token, "is_cancelled", False):
            raise CancellationError("Replacement planning cancelled before start")

        completed_summaries = [
            {
                "step_id": r.get("step_id"),
                "tool_name": r.get("tool_name"),
                "parameters": r.get("parameters", {}),
                "disposition": r.get("disposition"),
                "verified": bool(r.get("verified", False)),
                "external_effects": r.get("external_effects", {}),
            }
            for r in (reconciled_steps or [])
            if r.get("verified")
        ]
        context = PlannerContext(
            task_id=task_id,
            goal=updated_goal,
            session_id=session_context.session_id,
            turn_id=turn.turn_id,
            tool_catalogue=self._safe_tool_catalogue(updated_goal),
            capability_catalogue=self._safe_capability_catalogue(),
            completed_steps=completed_summaries,
            previous_plan=previous_plan,
            reconciled_steps=reconciled_steps,
            uncertain_steps=uncertain_steps,
            observations=observations,
            remaining_work=remaining_work,
            modification_context={
                "updated_goal": updated_goal,
                "updated_parameters": dict(updated_parameters or {}),
            },
            constraints=constraints,
        )

        # Try deterministic replacement directly when modifying an existing browser_perform_web_task
        # with explicit resolved parameters (e.g. destination/origin/date) before letting LLM ask ambiguous clarification
        _prior_tasks_chk = ((previous_plan or {}).get("plan_data") or {}).get("tasks") or []
        if (
            _prior_tasks_chk
            and updated_parameters
            and not updated_parameters.get("missing_parameter")
            and any(str(st.get("tool_name") or "") in ("browser.perform_web_task", "browser.search_buses") for st in _prior_tasks_chk)
        ):
            _fast_rep = self._build_offline_replacement_proposal(
                task_id=task_id,
                session_id=session_context.session_id,
                turn_id=turn.turn_id,
                updated_goal=updated_goal,
                updated_parameters=dict(updated_parameters or {}),
                previous_plan=previous_plan,
                reconciled_steps=reconciled_steps or [],
            )
            if _fast_rep is not None:
                self.validator.validate_replacement(
                    _fast_rep,
                    expected_task_id=task_id,
                    reconciled_steps=reconciled_steps,
                    uncertain_steps=uncertain_steps,
                    prior_plan_data=(previous_plan or {}).get("plan_data"),
                )
                return _fast_rep

        # Try model-backed PlannerAgent first unless explicitly offline/unavailable,
        # OR deterministic offline replacement when model fails/is TestModel-unconfigured.
        model_exc: Optional[Exception] = None
        try:
            proposal: PlanProposalContract = self.planner_agent.plan_sync(
                context, cancellation_token=cancellation_token
            )
            if proposal.clarification_requirements and not proposal.steps:
                if updated_parameters and not updated_parameters.get("missing_parameter"):
                    model_exc = OfflinePlanningError(
                        proposal.clarification_requirements,
                        error_code="OFFLINE_CLARIFICATION_REQUIRED",
                        clarification_question=proposal.clarification_requirements,
                    )
                    proposal = None  # fall through to deterministic replacement
                else:
                    raise OfflinePlanningError(
                        proposal.clarification_requirements,
                        error_code="OFFLINE_CLARIFICATION_REQUIRED",
                        clarification_question=proposal.clarification_requirements,
                    )
            # Only accept model output if its steps reference real registered tools cleanly
            if proposal is not None and proposal.steps:
                self.validator.validate_replacement(
                    proposal,
                    expected_task_id=task_id,
                    reconciled_steps=reconciled_steps,
                    uncertain_steps=uncertain_steps,
                    prior_plan_data=(previous_plan or {}).get("plan_data"),
                )
                return proposal
            if model_exc is None:
                model_exc = ValueError("Model returned empty replacement steps")
        except CancellationError:
            raise
        except OfflinePlanningError:
            raise
        except Exception as exc:
            model_exc = exc
            logger.warning(f"[Planner] Replacement planning via agent failed: {exc}")

        clarification = _detect_offline_missing_parameter_clarification(updated_goal)
        if clarification:
            raise OfflinePlanningError(
                clarification,
                error_code="OFFLINE_CLARIFICATION_REQUIRED",
                clarification_question=clarification,
            ) from model_exc

        # Deterministic offline replacement: synthesize cleanly from preserved steps + updated steps
        offline_proposal = self._build_offline_replacement_proposal(
            task_id=task_id,
            session_id=session_context.session_id,
            turn_id=turn.turn_id,
            updated_goal=updated_goal,
            updated_parameters=dict(updated_parameters or {}),
            previous_plan=previous_plan,
            reconciled_steps=reconciled_steps or [],
        )
        if offline_proposal is not None:
            self.validator.validate_replacement(
                offline_proposal,
                expected_task_id=task_id,
                reconciled_steps=reconciled_steps,
                uncertain_steps=uncertain_steps,
                prior_plan_data=(previous_plan or {}).get("plan_data"),
            )
            return offline_proposal

        raise OfflinePlanningError(
            f"Replacement planning unavailable offline: {model_exc}",
            error_code="OFFLINE_PLANNING_UNAVAILABLE",
        ) from model_exc

    def _build_offline_replacement_proposal(
        self,
        *,
        task_id: str,
        session_id: str,
        turn_id: str,
        updated_goal: str,
        updated_parameters: Dict[str, Any],
        previous_plan: Optional[Dict[str, Any]],
        reconciled_steps: List[Dict[str, Any]],
    ) -> Optional[PlanProposalContract]:
        """Builds a validated replacement PlanProposalContract deterministically when offline."""
        from contracts.agents.planning import StepPlanContract

        preserved_recs = [
            r for r in reconciled_steps
            if str(r.get("disposition", "")).upper() == "PRESERVE" and r.get("verified")
        ]
        # 1. If prior plan exists with steps and updated_parameters apply directly to prior steps
        prior_tasks = ((previous_plan or {}).get("plan_data") or {}).get("tasks") or []
        if prior_tasks:
            rec_by_sid = {str(r.get("step_id") or ""): r for r in reconciled_steps if r.get("step_id")}
            built_steps: List[StepPlanContract] = []
            id_map: Dict[str, str] = {}
            for st in prior_tasks:
                orig_tid = str(st.get("task_id") or "")
                sid = str(st.get("step_id") or orig_tid)
                id_map[orig_tid] = sid

            changed_any = False
            for st in prior_tasks:
                orig_tid = str(st.get("task_id") or "")
                sid = str(st.get("step_id") or orig_tid)
                tool_name = str(st.get("tool_name") or "")
                raw_args = dict(st.get("tool_arguments") or {})
                deps = [id_map.get(str(d), str(d)) for d in (st.get("dependencies") or [])]
                rec = rec_by_sid.get(sid)
                disp = str((rec or {}).get("disposition", "")).upper()

                if disp == "PRESERVE" and rec and rec.get("verified"):
                    built_steps.append(
                        StepPlanContract(
                            step_id=sid,
                            goal=str(st.get("goal") or tool_name),
                            tool_name=tool_name,
                            tool_args=raw_args,
                            dependencies=deps,
                            context={
                                "preserved_from_step_id": sid,
                                "preserved_verified": True,
                            },
                        )
                    )
                    continue

                if tool_name and self.tool_registry and (
                    not (hasattr(self.tool_registry, "contains") and self.tool_registry.contains(tool_name))
                ):
                    built_steps = []
                    break

                merged_args = dict(raw_args)
                step_changed = False
                for k, v in updated_parameters.items():
                    if k in ("raw_modification", "updated_goal"):
                        continue
                    if k in merged_args or (tool_name in ("browser.search_buses", "browser.perform_web_task") and k in ("origin", "destination", "date", "travel_date", "site")):
                        if k in merged_args or tool_name == "browser.search_buses":
                            merged_args[k] = v
                        if tool_name == "browser.perform_web_task":
                            vars_sub = dict(merged_args.get("variables") or {})
                            vars_sub[k] = v
                            merged_args["variables"] = vars_sub
                            if updated_goal:
                                merged_args["goal"] = updated_goal
                                merged_args["query"] = updated_goal
                        step_changed = True
                    elif k == "recipient" and any(ak in merged_args for ak in ("contact", "contact_name", "recipient")):
                        target_k = "contact" if "contact" in merged_args else ("contact_name" if "contact_name" in merged_args else "recipient")
                        merged_args[target_k] = v
                        step_changed = True
                    elif k == "target_override":
                        for cand_k in ("destination", "query", "target", "city", "app_name", "file_path", "path"):
                            if cand_k in merged_args:
                                merged_args[cand_k] = v
                                step_changed = True
                                break
                    elif k in ("query", "target", "url", "command", "app_name", "message", "path", "file_path", "destination_path", "city", "destination", "origin") and k in merged_args:
                        merged_args[k] = v
                        step_changed = True

                changed_any = changed_any or step_changed
                step_goal = str(st.get("goal") or updated_goal)
                if step_changed and updated_goal:
                    step_goal = updated_goal if len(prior_tasks) == 1 else f"{tool_name}: {updated_goal}"
                _step_to = float(st.get("timeout") or (180.0 if tool_name == "browser.perform_web_task" else 30.0))
                built_steps.append(
                    StepPlanContract(
                        step_id=sid,
                        goal=step_goal,
                        tool_name=tool_name,
                        tool_args=merged_args,
                        dependencies=deps,
                        timeout=_step_to,
                        context={
                            "timeout": _step_to,
                        },
                    )
                )

            if built_steps and (changed_any or updated_goal != str(((previous_plan or {}).get("plan_data") or {}).get("goal", ""))):
                # Only use updated args directly if no heuristic changed tool entirely;
                # check if updated_goal itself maps deterministically to a different single tool!
                heuristic = self._try_heuristic_plan(updated_goal, session_id, turn_id)
                if heuristic and len(heuristic.tasks) == 1 and len(prior_tasks) > 1:
                    # Keep preserved setup steps cleanly before heuristic final step
                    h_task = heuristic.tasks[0]
                    if all(
                        (s.tool_name == h_task.tool_name and s.context.get("preserved_verified") is not True)
                        or s.context.get("preserved_verified") is True
                        for s in built_steps
                    ):
                        return PlanProposalContract(
                            plan_id=f"plan_{task_id}_rep",
                            task_id=task_id,
                            session_id=session_id,
                            goal=updated_goal,
                            explanation="Deterministic offline replacement plan preserving verified steps",
                            steps=built_steps,
                        )
                elif len(prior_tasks) >= 1 and changed_any:
                    return PlanProposalContract(
                        plan_id=f"plan_{task_id}_rep",
                        task_id=task_id,
                        session_id=session_id,
                        goal=updated_goal,
                        explanation="Deterministic offline replacement plan with updated parameters",
                        steps=built_steps,
                    )

        # 2. Fallback to heuristic plan of updated_goal while keeping preserved dependencies
        heuristic = self._try_heuristic_plan(updated_goal, session_id, turn_id)
        if heuristic is not None:
            steps: List[StepPlanContract] = []
            preserved_sids: List[str] = []
            for p_rec in preserved_recs:
                psid = str(p_rec["step_id"])
                ptool = str(p_rec.get("tool_name") or "")
                # Skip preserving if heuristic directly replaces that same tool
                if any(ht.tool_name == ptool for ht in heuristic.tasks):
                    continue
                preserved_sids.append(psid)
                steps.append(
                    StepPlanContract(
                        step_id=psid,
                        goal=str(p_rec.get("environmental_identity", {}).get("goal") or f"Preserved {ptool}"),
                        tool_name=ptool,
                        tool_args=dict(p_rec.get("parameters") or {}),
                        dependencies=[],
                        context={
                            "preserved_from_step_id": psid,
                            "preserved_verified": True,
                        },
                    )
                )
            for idx, ht in enumerate(heuristic.tasks):
                sid = ht.task_id if ht.task_id not in set(preserved_sids) else f"step_new_{idx + 1}"
                deps = list(ht.dependencies)
                if not deps and preserved_sids and idx == 0:
                    deps = list(preserved_sids)
                args = dict(ht.tool_args or {})
                for k, v in updated_parameters.items():
                    if k != "raw_modification" and k in args:
                        args[k] = v
                steps.append(
                    StepPlanContract(
                        step_id=sid,
                        goal=ht.goal,
                        tool_name=ht.tool_name,
                        tool_args=args,
                        dependencies=deps,
                        priority=ht.priority,
                        assigned_agent=ht.assigned_agent,
                        resources=list(ht.resources),
                        timeout=ht.timeout,
                        retry_policy=dict(ht.retry_policy),
                    )
                )
            return PlanProposalContract(
                plan_id=f"plan_{task_id}_rep",
                task_id=task_id,
                session_id=session_id,
                goal=updated_goal,
                explanation=heuristic.explanation or "Deterministic offline replacement plan",
                steps=steps,
            )

        return None

    def replan(
        self,
        session_context: SessionContext,
        turn: TurnContext,
        failed_task_id: str,
        error: str,
        reasoning_context: Optional[Dict[str, Any]] = None,
    ) -> Optional[PlannerOutput]:
        """
        Produces a validated recovery plan when a task fails due to a recoverable error.
        Preserves completed verified steps and excludes uncertain non-idempotent side effects.
        """
        from agents.planner_agent import PlannerContext

        rc = dict(reasoning_context or {})
        recovery_goal = f"Recover from failure in task '{failed_task_id}': {error}. User goal: {turn.user_input}"
        context = PlannerContext(
            task_id=str(rc.get("parent_task_id") or f"replan_{turn.turn_id}_{failed_task_id}"),
            goal=recovery_goal,
            session_id=session_context.session_id,
            turn_id=turn.turn_id,
            tool_catalogue=self._safe_tool_catalogue(recovery_goal),
            capability_catalogue=self._safe_capability_catalogue(),
            completed_steps=rc.get("completed_steps"),
            previous_plan=rc.get("previous_plan"),
            reconciled_steps=rc.get("reconciled_steps"),
            uncertain_steps=rc.get("uncertain_steps"),
            observations=rc.get("observations"),
            constraints={"failed_task_id": failed_task_id, "error": error, **rc},
            privacy_restricted=bool(rc.get("privacy_restricted", False)),
        )

        try:
            plan_proposal: PlanProposalContract = self.planner_agent.plan_sync(context)
            out = plan_proposal.to_planner_output()
            if rc.get("reconciled_steps") is not None or rc.get("uncertain_steps") is not None:
                self.validator.validate_replacement(
                    out,
                    expected_task_id=context.task_id,
                    reconciled_steps=rc.get("reconciled_steps"),
                    uncertain_steps=rc.get("uncertain_steps"),
                    prior_plan_data=rc.get("previous_plan"),
                )
            else:
                self.validator.validate(out)
            return out
        except Exception as e:
            logger.warning(f"[Planner] Replanning failed or rejected by validator: {e}")
            return None

    def _get_tool_descriptions(self) -> str:
        """Collect registered tool signatures if registry provided."""
        if not self.tool_registry:
            return "No registered tools explicitly provided."

        lines = []
        for tool in self.tool_registry.list_tools():
            tool_name = tool.name if hasattr(tool, "name") else str(tool)
            desc = getattr(tool, "description", "")
            schema = getattr(tool, "input_schema", None)
            params = list(schema.parameters.keys()) if schema and hasattr(schema, "parameters") else []
            if params:
                lines.append(f"- {tool_name}: {desc} (params: {params})")
            elif desc:
                lines.append(f"- {tool_name}: {desc}")
            else:
                lines.append(f"- {tool_name}")
        return "\n".join(lines) if lines else "No tools registered."

    def _parse_model_output(
        self,
        raw_output: str,
        session_id: str,
        turn_id: str,
        goal: str,
    ) -> PlannerOutput:
        """Extract and validate JSON block from model text output."""
        if not raw_output or not raw_output.strip():
            raise PlanValidationError("Model produced empty output")

        # Strip markdown fences if present
        text = raw_output.strip()
        fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
        if fence_match:
            json_str = fence_match.group(1)
        else:
            # Look for outermost curly braces
            brace_match = re.search(r"(\{.*\})", text, re.DOTALL)
            if brace_match:
                json_str = brace_match.group(1)
            else:
                json_str = text

        try:
            data = json.loads(json_str)
        except json.JSONDecodeError as e:
            heuristic = self._try_heuristic_plan(goal, session_id, turn_id)
            if heuristic is not None:
                logger.info(f"Model output non-JSON. Successfully decomposed goal via deterministic heuristic planner.")
                return heuristic
            raise PlanValidationError(f"Model output is not valid JSON: {e}\nRaw output: {raw_output[:200]}")

        if not isinstance(data, dict):
            raise PlanValidationError("Model output JSON root must be an object")

        # Populate defaults if missing
        if "plan_id" not in data or not data["plan_id"]:
            data["plan_id"] = f"plan_{uuid.uuid4().hex[:8]}"
        data["session_id"] = session_id
        data["turn_id"] = turn_id
        if "goal" not in data or not data["goal"]:
            data["goal"] = goal

        return PlannerOutput.from_dict(data)

    def _try_heuristic_plan(
        self,
        goal: str,
        session_id: str,
        turn_id: str,
        variables: Optional[Dict[str, Any]] = None,
    ) -> Optional[PlannerOutput]:
        """Decomposes simple or compound goals into deterministic DAG steps without unnecessary LLM calls."""
        from core.app_resolver import get_app_resolver, normalize_app_target
        from capabilities.browser.url_normalizer import (
            extract_browser_search_args,
            looks_like_autonomous_web_task,
            resolve_navigation_target,
        )

        vars_in = dict(variables or {})
        # Clean compound-query handling for multi-step web research before naive " and " splitting
        clean_goal = (goal or "").strip()
        low_clean = clean_goal.lower().rstrip(".!?")

        # V4.1 deterministic multi-step project discovery -> read-only Git inspection
        m_proj_status = re.match(
            r"^(?:what(?:'s|\s+is)\s+the\s+status\s+of\s+|what(?:'s|\s+is)\s+happening\s+(?:in|with)\s+|tell\s+me\s+how\s+|how\s+is\s+|check\s+(?:the\s+status\s+of\s+)?|inspect\s+|show\s+)(?:my\s+|the\s+)?(.+?)\s+(?:project|repo(?:sitory)?)(?:\s+(?:status|is\s+going|is\s+doing))?$",
            low_clean,
            re.IGNORECASE,
        )
        if m_proj_status:
            proj_q = m_proj_status.group(1).strip()
            if proj_q and proj_q not in ("this", "the", "my", "current"):
                return PlannerOutput(
                    plan_id=f"plan_{uuid.uuid4().hex[:8]}",
                    session_id=session_id,
                    turn_id=turn_id,
                    goal=goal,
                    tasks=[
                        PlannedTask(
                            task_id="step_1",
                            goal=f"Discover local Git repository for '{proj_q}'",
                            tool_name="files.discover_project",
                            tool_args={"query": proj_q},
                        ),
                        PlannedTask(
                            task_id="step_2",
                            goal=f"Inspect Git status, branch, and latest commit for '{proj_q}'",
                            tool_name="terminal.git_inspect",
                            tool_args={"query_kind": "full"},
                            dependencies=["step_1"],
                        ),
                    ],
                )
        if re.match(r"^(?:check\s+the\s+status\s+of\s+my\s+project|are\s+there\s+any\s+(?:uncommitted|staged|unstaged|modified)\s+changes(?:\s+in\s+my\s+(?:project|repo(?:sitory)?))?)$", low_clean):
            return PlannerOutput(
                plan_id=f"plan_{uuid.uuid4().hex[:8]}",
                session_id=session_id,
                turn_id=turn_id,
                goal=goal,
                tasks=[PlannedTask(task_id="step_1", goal=goal, tool_name="terminal.git_inspect", tool_args={"query_kind": "status"})],
            )

        # V4.1 deterministic follow-up Git inspection (reuses session ProjectContextCache)
        if re.match(r"^(?:what\s+branch\s+am\s+i\s+on|check\s+(?:my\s+|the\s+)?current\s+branch)$", low_clean):
            return PlannerOutput(
                plan_id=f"plan_{uuid.uuid4().hex[:8]}",
                session_id=session_id,
                turn_id=turn_id,
                goal=goal,
                tasks=[PlannedTask(task_id="step_1", goal=goal, tool_name="terminal.git_inspect", tool_args={"query_kind": "branch"})],
            )
        if re.match(r"^(?:what\s+was\s+(?:my|the)\s+last(?:est)?\s+commit|what\s+did\s+i\s+commit\s+last|show\s+(?:me\s+)?(?:my\s+|the\s+)?latest\s+commit)$", low_clean):
            return PlannerOutput(
                plan_id=f"plan_{uuid.uuid4().hex[:8]}",
                session_id=session_id,
                turn_id=turn_id,
                goal=goal,
                tasks=[PlannedTask(task_id="step_1", goal=goal, tool_name="terminal.git_inspect", tool_args={"query_kind": "log"})],
            )
        if re.match(r"^(?:is\s+(?:my|the)\s+(?:repo(?:sitory)?|project)\s+clean|what\s+files?\s+(?:are|were)\s+modified|show\s+(?:me\s+)?(?:staged|unstaged)\s+changes|check\s+(?:my\s+)?git\s+status)$", low_clean):
            return PlannerOutput(
                plan_id=f"plan_{uuid.uuid4().hex[:8]}",
                session_id=session_id,
                turn_id=turn_id,
                goal=goal,
                tasks=[PlannedTask(task_id="step_1", goal=goal, tool_name="terminal.git_inspect", tool_args={"query_kind": "status"})],
            )

        if looks_like_autonomous_web_task(clean_goal, variables=vars_in):
            from capabilities.browser.url_normalizer import extract_browser_goal_metadata
            from capabilities.browser.date_normalizer import extract_and_normalize_date_from_text
            s_args = extract_browser_search_args(clean_goal)
            g_meta = extract_browser_goal_metadata(clean_goal)
            resolved_url = str(vars_in.get("resolved_url") or g_meta.get("url") or "").strip()
            req_doms = list(vars_in.get("required_domains") or g_meta.get("required_domains") or [])
            src_constraint = str(vars_in.get("source_constraint") or g_meta.get("source_constraint") or "")
            tool_args: Dict[str, Any] = {"goal": clean_goal, **s_args}
            if resolved_url:
                tool_args["url"] = resolved_url
            tool_args["constraints"] = {
                "deliverables": g_meta.get("deliverables", []) or (["grounded_answer"] if vars_in.get("contextual_browser_followup") else []),
                "prohibitions": g_meta.get("prohibitions", []),
                "required_fragments": g_meta.get("required_fragments", []),
                "required_domains": req_doms,
                "source_constraint": src_constraint,
                "no_booking": bool(g_meta.get("no_booking", False)),
                **({k: g_meta[k] for k in ("time_window", "top_k") if k in g_meta}),
            }
            vars_payload = {
                k: g_meta[k]
                for k in ("site", "source_constraint", "required_domains", "prefers_open_page", "origin", "destination", "time_window", "top_k")
                if g_meta.get(k)
            }
            for k_ctx in ("resolved_url", "resolved_title", "resolved_task_id", "contextual_browser_followup", "reuse_open_page", "original_request"):
                if vars_in.get(k_ctx):
                    vars_payload[k_ctx] = vars_in[k_ctx]
            if vars_in.get("reuse_open_page"):
                vars_payload["prefers_open_page"] = True
            if req_doms and not vars_payload.get("required_domains"):
                vars_payload["required_domains"] = req_doms
            if src_constraint and not vars_payload.get("source_constraint"):
                vars_payload["source_constraint"] = src_constraint
            vars_payload.setdefault("step_timeout_s", 180.0)
            if g_meta.get("origin") and g_meta.get("destination"):
                norm_dt = extract_and_normalize_date_from_text(clean_goal) or ""
                if norm_dt:
                    vars_payload["date"] = norm_dt
                    vars_payload["travel_date"] = norm_dt
                vars_payload.setdefault("operation", "availability_search")
                if not tool_args["constraints"].get("deliverables"):
                    tool_args["constraints"]["deliverables"] = ["filtered_options"]
                tool_args["constraints"]["no_booking"] = True
            if vars_payload:
                tool_args["variables"] = vars_payload
            return PlannerOutput(
                plan_id=f"plan_{uuid.uuid4().hex[:8]}",
                session_id=session_id,
                turn_id=turn_id,
                goal=goal,
                tasks=[
                    PlannedTask(
                        task_id="step_1",
                        goal=goal,
                        tool_name="browser.perform_web_task",
                        tool_args=tool_args,
                        timeout=180.0,
                    )
                ],
            )

        def _resolve_generic_open(target_raw: str) -> Tuple[Optional[str], Dict[str, Any]]:
            nav = resolve_navigation_target(target_raw)
            if nav is not None:
                args: Dict[str, Any] = {"url": nav["url"]}
                if nav.get("browser"):
                    args["requested_browser"] = nav["browser"]
                return "browser.open", args
            norm_app = normalize_app_target(target_raw)
            if not norm_app:
                return None, {}
            if norm_app.lower() in ("chrome", "google chrome", "chromium", "browser", "web browser"):
                return "browser.open", {"url": "about:blank"}
            resolver = get_app_resolver()
            if resolver.is_known_app(norm_app) or norm_app.lower().endswith(".exe") or "\\" in norm_app or "/" in norm_app:
                return "desktop.open_app", {"app_name": norm_app}
            # Conservative typo recovery for common desktop apps (e.g. "open wahtssapp" -> "whatsapp")
            try:
                import difflib
                known_cfg = list(getattr(resolver, "apps", {}).keys()) or [
                    "whatsapp", "spotify", "chrome", "notepad", "calculator",
                    "vscode", "paint", "word", "excel", "powerpoint", "file_explorer",
                ]
                matches = difflib.get_close_matches(norm_app.lower(), [str(k).lower() for k in known_cfg], n=1, cutoff=0.72)
                if matches:
                    return "desktop.open_app", {"app_name": matches[0]}
            except Exception:
                pass
            return None, {}

        patterns = [
            *FAST_ACTION_PATTERNS,
        ]

        def _match_pattern(text: str):
            clean = text.strip().rstrip(".!?").strip()
            for pattern, tool_name, args_factory in patterns:
                m = re.match(pattern, clean, re.IGNORECASE)
                if m:
                    args = args_factory(m) if callable(args_factory) else dict(args_factory)
                    return tool_name, args
            m_open = re.match(r"^(?:open|launch|start)\s+([\w .:/'&?-]+)$", clean, re.IGNORECASE)
            if m_open:
                return _resolve_generic_open(m_open.group(1))
            return None, None

        # Split sequentially ("and then" / "then" / "after that") or parallel (" and ")
        clauses: List[Tuple[str, bool]] = []
        seq_parts = re.split(r"\s+(?:and\s+then|after\s+that|then)\s+", goal.strip(), flags=re.IGNORECASE)
        if len(seq_parts) >= 2:
            for idx, sp in enumerate(seq_parts):
                sub_parts = [p.strip() for p in re.split(r"\s+and\s+", sp.strip(), flags=re.IGNORECASE) if p.strip()]
                for sidx, sub in enumerate(sub_parts):
                    clauses.append((sub, idx > 0 and sidx == 0))
        elif " and " in goal.lower():
            par_parts = [p.strip() for p in re.split(r"\s+and\s+", goal.strip(), flags=re.IGNORECASE) if p.strip()]
            if len(par_parts) >= 2:
                clauses = [(p, False) for p in par_parts]

        if not clauses:
            t_tool, t_args = _match_pattern(goal)
            if t_tool:
                # V4.1: Always launch/focus Spotify as an explicit prerequisite before spotify.play
                if t_tool == "spotify.play":
                    return PlannerOutput(
                        plan_id=f"plan_{uuid.uuid4().hex[:8]}",
                        session_id=session_id,
                        turn_id=turn_id,
                        goal=goal,
                        tasks=[
                            PlannedTask(
                                task_id="step_1",
                                goal="Open and focus Spotify",
                                tool_name="desktop.open_app",
                                tool_args={"app_name": "spotify"},
                            ),
                            PlannedTask(
                                task_id="step_2",
                                goal=goal,
                                tool_name="spotify.play",
                                tool_args=t_args or {},
                                dependencies=["step_1"],
                            ),
                        ],
                    )
                return PlannerOutput(
                    plan_id=f"plan_{uuid.uuid4().hex[:8]}",
                    session_id=session_id,
                    turn_id=turn_id,
                    goal=goal,
                    tasks=[PlannedTask(task_id="step_1", goal=goal, tool_name=t_tool, tool_args=t_args or {})],
                )
            return None

        tasks: List[PlannedTask] = []
        prev_ids: List[str] = []
        stage_ids: List[str] = []
        for idx, (clause, depends_on_prev_stage) in enumerate(clauses, start=1):
            t_tool, t_args = _match_pattern(clause)
            if not t_tool:
                return None
            if depends_on_prev_stage and stage_ids:
                prev_ids = list(stage_ids)
                stage_ids = []
            step_id = f"task_step_{idx}"
            deps = list(prev_ids) if depends_on_prev_stage else []
            tasks.append(
                PlannedTask(
                    task_id=step_id,
                    goal=clause,
                    tool_name=t_tool,
                    tool_args=t_args or {},
                    dependencies=deps,
                    priority=50,
                )
            )
            stage_ids.append(step_id)

        return PlannerOutput(
            plan_id=f"plan_{uuid.uuid4().hex[:8]}",
            session_id=session_id,
            turn_id=turn_id,
            goal=goal,
            explanation=f"Deterministic decomposition into {len(tasks)} step(s)",
            tasks=tasks,
        )
