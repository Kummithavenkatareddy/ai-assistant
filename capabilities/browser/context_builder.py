"""
Task-Scoped Context Builder and Decision Prompt Builder for Browser Decision Engine.
capabilities/browser/context_builder.py

Builds compact, bounded, task-scoped decision contexts from BrowserTaskContext
and BrowserObservation. Prevents DOM bloat and LLM context pollution.
Enforces the invariant:
A new context is constructed after every meaningful verified step.
"""

from __future__ import annotations

import time
import json
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, field, asdict

from contracts.browser import (
    BrowserTaskContext,
    BrowserObservation,
    SemanticElement,
)


@dataclass
class BrowserDecisionContext:
    """
    Task-scoped representation needed for the current decision.
    Guarantees no raw DOM or unrelated conversation history is passed.
    """
    goal: str
    current_milestone: Optional[str]
    completed_milestones: List[str]
    pending_milestones: List[str]
    user_constraints: Dict[str, Any]
    relevant_variables: Dict[str, Any]
    page_type: str
    current_url: str
    page_title: str
    candidate_elements: List[Dict[str, Any]]
    forms: List[Dict[str, Any]]
    selected_values: Dict[str, Any]
    dialogs: List[Dict[str, Any]]
    errors: List[str]
    recent_actions: List[Dict[str, Any]]
    last_action: Optional[Dict[str, Any]] = None
    last_action_result: Optional[Dict[str, Any]] = None
    last_verification: Dict[str, Any] = field(default_factory=dict)
    recovery_state: Dict[str, Any] = field(default_factory=dict)
    pending_user_action: Optional[Dict[str, Any]] = None
    last_observation_summary: str = ""
    observation_id: str = ""
    fingerprint: str = ""
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class BrowserContextBuilder:
    """
    Constructs a BrowserDecisionContext from active BrowserTaskContext and BrowserObservation.
    Enforces element bounding, redaction, and observation-scoped grounding.
    """

    def __init__(
        self,
        max_candidates: int = 40,
        max_recent_actions: int = 5,
        max_elements: Optional[int] = None,
        max_history: Optional[int] = None,
    ) -> None:
        self.max_candidates = max_elements if max_elements is not None else max_candidates
        self.max_recent_actions = max_history if max_history is not None else max_recent_actions

    def build(
        self,
        task_context: BrowserTaskContext,
        observation: BrowserObservation,
    ) -> BrowserDecisionContext:
        """
        Builds a compact decision context prioritizing elements relevant to current milestone.
        """
        # Filter and summarize candidate interactive elements
        candidates: List[Dict[str, Any]] = []
        for el in observation.interactive_elements:
            target_desc = el.name or el.label or el.placeholder or el.text or el.element_id
            candidates.append({
                "id": el.element_id,
                "role": el.role or el.tag,
                "text": el.text[:60] if el.text else "",
                "label": el.label[:60] if el.label else "",
                "name": el.name[:60] if el.name else "",
                "placeholder": el.placeholder[:60] if el.placeholder else "",
                "semantic_target": target_desc[:80],
                "enabled": el.enabled,
                "visible": getattr(el, "visible", True),
                "selected": el.selected,
                "value": "[REDACTED]" if el.is_sensitive else el.value[:60],
            })
            if len(candidates) >= self.max_candidates:
                break

        # Extract bounded recent actions
        recent = task_context.recent_actions[-self.max_recent_actions:] if task_context.recent_actions else []

        # Last action and verification
        last_act = task_context.last_action or (recent[-1] if recent else None)
        last_verif = dict(task_context.last_verification or task_context.last_verified_state or {})

        return BrowserDecisionContext(
            goal=task_context.goal,
            current_milestone=task_context.current_milestone,
            completed_milestones=list(task_context.completed_milestones),
            pending_milestones=list(task_context.pending_milestones),
            user_constraints=dict(task_context.constraints),
            relevant_variables=dict(task_context.variables),
            page_type=observation.page_type,
            current_url=observation.url,
            page_title=observation.title,
            candidate_elements=candidates,
            forms=list(observation.forms),
            selected_values=dict(observation.selected_values),
            dialogs=list(observation.dialogs),
            errors=list(observation.errors),
            recent_actions=list(recent),
            last_action=last_act,
            last_action_result=task_context.last_action_result,
            last_verification=last_verif,
            recovery_state=dict(task_context.recovery_state),
            pending_user_action=dict(task_context.pending_user_action) if task_context.pending_user_action else None,
            last_observation_summary=observation.visible_text_summary[:300] if observation.visible_text_summary else "",
            observation_id=observation.observation_id or getattr(observation, "fingerprint", ""),
            fingerprint=observation.fingerprint,
        )


class BrowserDecisionPromptBuilder:
    """
    Constructs bounded, structured prompts for the large LLM when escalation occurs.
    Enforces:
    1. Only current observation elements are presented.
    2. Model is prohibited from inventing element IDs or returning multi-step scripts.
    3. Exactly ONE action per decision.
    """

    @staticmethod
    def build_prompt(ctx: BrowserDecisionContext) -> str:
        """Constructs the structured LLM prompt."""
        candidates_formatted = []
        for c in ctx.candidate_elements[:20]:
            label = c.get("name") or c.get("label") or c.get("placeholder") or c.get("text") or ""
            candidates_formatted.append(
                f"- ID: {c['id']} | Role: {c['role']} | Label: '{label}' | Value: '{c.get('value', '')}' | Enabled: {c.get('enabled', True)}"
            )

        candidates_str = "\n".join(candidates_formatted) if candidates_formatted else "No interactive elements detected."
        recent_actions_str = json.dumps(ctx.recent_actions, indent=2) if ctx.recent_actions else "None"
        last_verif_str = json.dumps(ctx.last_verification, indent=2) if ctx.last_verification else "None"

        return f"""You are an authoritative browser decision maker. You decide the SINGLE next action.

GOAL: {ctx.goal}
CURRENT MILESTONE: {ctx.current_milestone or 'GENERAL'}
CURRENT URL: {ctx.current_url}
PAGE TITLE: {ctx.page_title} (Type: {ctx.page_type})
OBSERVATION ID: {ctx.observation_id}

PAGE SUMMARY:
{ctx.last_observation_summary or 'No text summary'}

AVAILABLE INTERACTIVE ELEMENTS (GROUNDED):
{candidates_str}

RELEVANT VARIABLES:
{json.dumps(ctx.relevant_variables, indent=2)}

USER CONSTRAINTS:
{json.dumps(ctx.user_constraints, indent=2)}

RECENT ACTIONS:
{recent_actions_str}

LAST ACTION VERIFICATION:
{last_verif_str}

STRICT INVARIANTS:
1. Return exactly ONE next action as valid JSON. NEVER generate a multi-step plan or array of actions.
2. Select target ONLY from the available element IDs listed above (e.g. '{ctx.candidate_elements[0]['id'] if ctx.candidate_elements else "obs_1_e1"}').
3. NEVER invent selectors, CSS, or element IDs not present in the list above.
4. If user intervention is required (e.g. Payment, OTP, CAPTCHA), set decision="REQUEST_USER".
5. If the goal is completely fulfilled, set decision="COMPLETE".
6. If no valid action can be taken from this state, set decision="BLOCKED".

Response format (JSON only):
{{
  "decision": "ACT",
  "action": {{
    "type": "fill" | "click" | "select" | "press" | "scroll" | "wait" | "request_user" | "complete" | "blocked",
    "element_id": "<exact_id_from_above>",
    "value": "<text_if_fill_or_select>"
  }},
  "reason": "<short explanation>",
  "confidence": 0.95
}}
"""


__all__ = [
    "BrowserDecisionContext",
    "BrowserContextBuilder",
    "BrowserDecisionPromptBuilder",
]
