"""
Authoritative Context Assembler for Sam.
core/context_assembler.py

Constructs bounded, structured context for every decision cycle.
Context is composed from 9 explicit sources:
1. GoalContext
2. TaskStateContext
3. ConversationContext
4. ObservationContext
5. RelevantMemoryContext
6. UserPreferenceContext
7. ToolCapabilityContext
8. ConstraintContext
9. RecoveryContext

Governing Invariants:
1. Task state is authoritative, not LLM memory.
2. The context explicitly distinguishes:
   - verified facts
   - observed facts
   - inferred facts
   - historical memory
   - proposed actions
3. Historical memory is never treated as current browser/desktop state.
4. For browser tasks, observation-scoped IDs are mandatory (obs_{id}_*).
5. For every iteration, context is rebuilt after verification.
6. Context and prompt sizes are strictly bounded to prevent context window bloat.
7. Telemetry logging reports category sizes and token estimates without logging sensitive raw data.
"""

from __future__ import annotations

import re
import time
import uuid
import json
from typing import Optional, Dict, Any, List, Set, Union, TYPE_CHECKING

from logs.logger import logger
from contracts.task_state import CanonicalTaskState, TaskStateEnum
from contracts.context import (
    GoalContext,
    TaskStateContext,
    ConversationContext,
    ObservationContext,
    RelevantMemoryContext,
    UserPreferenceContext,
    ToolCapabilityContext,
    ConstraintContext,
    RecoveryContext,
    DecisionContext,
)

if TYPE_CHECKING:
    from memory.layered_memory_manager import MemoryContextBundle


def _scope_element_id(obs_id: str, raw_id: str, index: int) -> str:
    """
    Enforces observation-scoped ID formatting for browser and desktop interactive elements.
    Format: obs_{id}_{cleaned_raw_id} or obs_{id}_e{index}.
    """
    clean_obs_id = obs_id.strip() if obs_id else "obs_default"
    clean_raw_id = str(raw_id).strip() if raw_id else f"e{index}"
    # If already prefixed by this observation ID, retain it
    if clean_raw_id.startswith(f"{clean_obs_id}_"):
        return clean_raw_id
    # Clean up non-alphanumeric chars
    sanitized = re.sub(r"[^\w\-]", "_", clean_raw_id)
    return f"{clean_obs_id}_{sanitized}"


class ContextAssembler:
    """
    Authoritative factory for constructing bounded, multi-layered decision contexts.
    Guarantees isolation of historical memory from current live state,
    observation-scoped element identification, and strict size caps.
    """

    DEFAULT_MAX_VISIBLE_CHARS: int = 600
    DEFAULT_MAX_CANDIDATE_ELEMENTS: int = 25
    DEFAULT_MAX_CONVERSATION_TURNS: int = 5
    DEFAULT_MAX_SEMANTIC_CHARS: int = 800
    DEFAULT_MAX_EPISODIC_CHARS: int = 800

    def __init__(
        self,
        max_candidate_elements: int = DEFAULT_MAX_CANDIDATE_ELEMENTS,
        max_visible_chars: int = DEFAULT_MAX_VISIBLE_CHARS,
        max_conversation_turns: int = DEFAULT_MAX_CONVERSATION_TURNS,
    ) -> None:
        self.max_candidate_elements = max_candidate_elements
        self.max_visible_chars = max_visible_chars
        self.max_conversation_turns = max_conversation_turns

    def assemble(
        self,
        task_state: Union[CanonicalTaskState, Dict[str, Any]],
        observation: Optional[Union[Dict[str, Any], Any]] = None,
        memory_bundle: Optional[MemoryContextBundle] = None,
        conversation_history: Optional[List[Dict[str, str]]] = None,
        available_tools: Optional[List[Union[Dict[str, Any], str]]] = None,
        user_preferences: Optional[Dict[str, Any]] = None,
        inferred_facts: Optional[List[str]] = None,
        constraints: Optional[List[str]] = None,
        safety_rules: Optional[List[str]] = None,
        decision_cycle: int = 1,
    ) -> DecisionContext:
        """
        Assembles all 9 context layers into an authoritative DecisionContext.
        Rebuilds context freshly to ensure previous state/actions are not assumed valid.
        """
        # 1. Goal Context
        goal_ctx = self._assemble_goal_context(task_state)

        # 2. Task State Context (authoritative)
        task_state_ctx = self._assemble_task_state_context(task_state)

        # 3. Conversation Context (bounded)
        conv_ctx = self._assemble_conversation_context(task_state, conversation_history)

        # 4. Observation Context (live, observation-scoped IDs mandatory)
        obs_ctx = self._assemble_observation_context(observation)

        # 5. Relevant Memory Context (historical reference only)
        mem_ctx = self._assemble_memory_context(memory_bundle)

        # 6. User Preference Context (scoped)
        pref_ctx = self._assemble_user_preference_context(user_preferences, memory_bundle)

        # 7. Tool Capability Context
        tool_ctx = self._assemble_tool_context(available_tools, task_state_ctx)

        # 8. Constraint Context
        constraint_ctx = self._assemble_constraint_context(constraints, safety_rules, task_state)

        # 9. Recovery Context
        recovery_ctx = self._assemble_recovery_context(task_state)

        # Construct final DecisionContext
        assembly_id = f"asm_{obs_ctx.observation_id}_{int(time.time() * 1000)}"
        context = DecisionContext(
            goal_context=goal_ctx,
            task_state_context=task_state_ctx,
            conversation_context=conv_ctx,
            observation_context=obs_ctx,
            relevant_memory_context=mem_ctx,
            user_preference_context=pref_ctx,
            tool_capability_context=tool_ctx,
            constraint_context=constraint_ctx,
            recovery_context=recovery_ctx,
            decision_cycle=decision_cycle,
            assembly_id=assembly_id,
            inferred_facts=inferred_facts or [],
        )

        # Emit privacy-safe telemetry log
        self.log_context_telemetry(context)

        return context

    def _assemble_goal_context(
        self,
        task_state: Union[CanonicalTaskState, Dict[str, Any]],
    ) -> GoalContext:
        if isinstance(task_state, CanonicalTaskState):
            root_goal = task_state.goal
            current_milestone = task_state.current_milestone
            constraints = list(task_state.constraints.keys()) if isinstance(task_state.constraints, dict) else []
        else:
            root_goal = task_state.get("goal", "")
            current_milestone = task_state.get("current_milestone")
            raw_c = task_state.get("constraints", {})
            constraints = list(raw_c.keys()) if isinstance(raw_c, dict) else list(raw_c)

        # Extract milestones if structured
        completed: List[str] = []
        pending: List[str] = []
        if isinstance(task_state, CanonicalTaskState):
            # Check checkpoints for milestone progress
            for cp in task_state.checkpoints:
                m = cp.get("milestone")
                if m and m not in completed:
                    completed.append(m)
        elif isinstance(task_state, dict):
            completed = task_state.get("completed_milestones", [])
            pending = task_state.get("pending_milestones", [])

        return GoalContext(
            root_goal=root_goal,
            current_milestone=current_milestone,
            completed_milestones=completed,
            pending_milestones=pending,
            completion_criteria=constraints,
        )

    def _assemble_task_state_context(
        self,
        task_state: Union[CanonicalTaskState, Dict[str, Any]],
    ) -> TaskStateContext:
        if isinstance(task_state, CanonicalTaskState):
            return TaskStateContext(
                task_id=task_state.task_id,
                session_id=task_state.session_id,
                conversation_id=task_state.conversation_id,
                status=task_state.status,
                current_state=task_state.current_state,
                variables=dict(task_state.variables),
                verified_artifacts=list(task_state.verified_artifacts),
                checkpoints=list(task_state.checkpoints),
                active_agent=task_state.active_agent,
                active_tool=task_state.active_tool,
                retry_count=task_state.retry_count,
                waiting_reason=task_state.waiting_reason,
            )
        else:
            return TaskStateContext(
                task_id=str(task_state.get("task_id", "")),
                session_id=str(task_state.get("session_id", "")),
                conversation_id=str(task_state.get("conversation_id", "")),
                status=str(task_state.get("status", TaskStateEnum.RUNNING.value)),
                current_state=str(task_state.get("current_state", "")),
                variables=dict(task_state.get("variables", {})),
                verified_artifacts=list(task_state.get("verified_artifacts", [])),
                checkpoints=list(task_state.get("checkpoints", [])),
                active_agent=task_state.get("active_agent"),
                active_tool=task_state.get("active_tool"),
                retry_count=int(task_state.get("retry_count", 0)),
                waiting_reason=task_state.get("waiting_reason"),
            )

    def _assemble_conversation_context(
        self,
        task_state: Union[CanonicalTaskState, Dict[str, Any]],
        conversation_history: Optional[List[Dict[str, str]]],
    ) -> ConversationContext:
        conv_id = ""
        pending_q = None
        pending_in = None

        if isinstance(task_state, CanonicalTaskState):
            conv_id = task_state.conversation_id
            pending_q = task_state.pending_question
            pending_in = task_state.pending_user_input
        elif isinstance(task_state, dict):
            conv_id = str(task_state.get("conversation_id", ""))
            pending_q = task_state.get("pending_question")
            pending_in = task_state.get("pending_user_input")

        bounded_turns: List[Dict[str, str]] = []
        if conversation_history:
            # Bound conversation context to the latest turns
            for turn in conversation_history[-self.max_conversation_turns:]:
                role = str(turn.get("role", "user"))
                content = str(turn.get("content", ""))
                # Bound turn content length to 400 chars to avoid prompt bloating
                bounded_turns.append({"role": role, "content": content[:400]})

        return ConversationContext(
            conversation_id=conv_id,
            recent_turns=bounded_turns,
            pending_question=pending_q,
            pending_user_input=pending_in,
            max_turns=self.max_conversation_turns,
        )

    def _assemble_observation_context(
        self,
        observation: Optional[Union[Dict[str, Any], Any]],
    ) -> ObservationContext:
        """
        Assembles live observation context and enforces observation-scoped IDs.
        """
        if observation is None:
            default_obs_id = f"obs_init_{int(time.time() * 1000) % 100000}"
            return ObservationContext(
                observation_id=default_obs_id,
                observation_type="system",
                visible_summary="No observation received yet.",
            )

        # Extract attributes from BrowserObservation or dict
        if hasattr(observation, "observation_id"):
            obs_id = getattr(observation, "observation_id", "") or f"obs_{int(time.time() * 1000) % 100000}"
            obs_type = "browser"
            url = getattr(observation, "url", "")
            title = getattr(observation, "title", "")
            page_type = getattr(observation, "page_type", "generic")
            summary = getattr(observation, "visible_text_summary", "")[:self.max_visible_chars]
            raw_elements = getattr(observation, "interactive_elements", [])
            selected_vals = getattr(observation, "selected_values", {})
            errors = list(getattr(observation, "errors", []))
            fingerprint = getattr(observation, "fingerprint", "")
        elif isinstance(observation, dict):
            obs_id = str(observation.get("observation_id") or f"obs_{int(time.time() * 1000) % 100000}")
            obs_type = str(observation.get("observation_type", "browser"))
            url = str(observation.get("url", observation.get("url_or_target", "")))
            title = str(observation.get("title", ""))
            page_type = str(observation.get("page_type", "generic"))
            summary = str(observation.get("visible_text_summary", observation.get("visible_summary", "")))[:self.max_visible_chars]
            raw_elements = observation.get("interactive_elements", observation.get("candidate_elements", []))
            selected_vals = dict(observation.get("selected_values", {}))
            errors = list(observation.get("errors", []))
            fingerprint = str(observation.get("fingerprint", ""))
        else:
            obs_id = f"obs_{int(time.time() * 1000) % 100000}"
            obs_type = "generic"
            url = str(getattr(observation, "url", ""))
            title = str(getattr(observation, "title", ""))
            page_type = "generic"
            summary = str(getattr(observation, "summary", ""))[:self.max_visible_chars]
            raw_elements = list(getattr(observation, "elements", []))
            selected_vals = {}
            errors = []
            fingerprint = ""

        # Enforce observation-scoped IDs for all candidate interactive elements
        scoped_elements: List[Dict[str, Any]] = []
        for idx, el in enumerate(raw_elements[:self.max_candidate_elements]):
            el_dict: Dict[str, Any] = el.to_dict() if hasattr(el, "to_dict") else dict(el) if isinstance(el, dict) else {"id": str(el)}
            raw_id = el_dict.get("element_id") or el_dict.get("id") or f"e{idx}"
            scoped_id = _scope_element_id(obs_id, str(raw_id), idx)

            scoped_elements.append({
                "id": scoped_id,
                "role": el_dict.get("role", "interactive"),
                "name": el_dict.get("name") or el_dict.get("label") or el_dict.get("text") or el_dict.get("placeholder", ""),
                "tag": el_dict.get("tag", ""),
                "value": el_dict.get("value", ""),
                "enabled": el_dict.get("enabled", True),
            })

        return ObservationContext(
            observation_id=obs_id,
            observation_type=obs_type,
            url_or_target=url,
            title=title,
            page_type=page_type,
            candidate_elements=scoped_elements,
            visible_summary=summary,
            selected_values=selected_vals,
            errors=errors,
            fingerprint=fingerprint,
        )

    def _assemble_memory_context(
        self,
        memory_bundle: Optional[MemoryContextBundle],
    ) -> RelevantMemoryContext:
        semantic_list: List[Dict[str, Any]] = []
        episodic_list: List[Dict[str, Any]] = []

        if memory_bundle:
            for sem in memory_bundle.semantic_memories:
                semantic_list.append(sem.to_dict() if hasattr(sem, "to_dict") else dict(sem))
            for ep in memory_bundle.episodic_memories:
                episodic_list.append(ep.to_dict() if hasattr(ep, "to_dict") else dict(ep))

        return RelevantMemoryContext(
            semantic_memories=semantic_list,
            episodic_memories=episodic_list,
        )

    def _assemble_user_preference_context(
        self,
        user_preferences: Optional[Dict[str, Any]],
        memory_bundle: Optional[MemoryContextBundle],
    ) -> UserPreferenceContext:
        prefs: Dict[str, Any] = {}
        if user_preferences:
            prefs.update(user_preferences)
        if memory_bundle and memory_bundle.user_preferences:
            for p in memory_bundle.user_preferences:
                k = getattr(p, "key", getattr(p, "preference_key", None))
                v = getattr(p, "value", getattr(p, "preference_value", None))
                if k and v is not None:
                    prefs[k] = v

        return UserPreferenceContext(preferences=prefs)

    def _assemble_tool_context(
        self,
        available_tools: Optional[List[Union[Dict[str, Any], str]]],
        task_state_ctx: TaskStateContext,
    ) -> ToolCapabilityContext:
        tool_list: List[Dict[str, Any]] = []
        if available_tools:
            for t in available_tools:
                if isinstance(t, dict):
                    tool_list.append(t)
                else:
                    tool_list.append({"name": str(t), "description": f"Execute action {t}"})
        else:
            # Default standard browser action set
            tool_list = [
                {"name": "click", "description": "Click an interactive element specified by observation-scoped id"},
                {"name": "fill", "description": "Type text into an input field specified by observation-scoped id"},
                {"name": "select", "description": "Select an option from a dropdown element"},
                {"name": "wait", "description": "Wait for environmental changes or page load"},
                {"name": "scroll", "description": "Scroll the active viewport"},
                {"name": "complete", "description": "Signal that the goal has been fully fulfilled"},
                {"name": "request_user", "description": "Request human intervention for 2FA, OTP, or CAPTCHA"},
                {"name": "desktop.open_app", "description": "Launch or focus a desktop application"},
                {"name": "desktop.close_app", "description": "Close a running desktop application"},
            ]

        return ToolCapabilityContext(available_tools=tool_list)

    def _assemble_constraint_context(
        self,
        constraints: Optional[List[str]],
        safety_rules: Optional[List[str]],
        task_state: Union[CanonicalTaskState, Dict[str, Any]],
    ) -> ConstraintContext:
        c_list = list(constraints) if constraints else []
        s_list = list(safety_rules) if safety_rules else [
            "Never perform financial transactions or checkout without explicit confirmation.",
            "Never invent or guess element selectors; use only live observation-scoped IDs.",
            "Do not execute multi-step scripts; return exactly one next action.",
        ]

        read_only = False
        requires_conf: List[str] = ["payment", "booking_confirmation", "delete", "destructive"]

        if isinstance(task_state, CanonicalTaskState):
            if isinstance(task_state.constraints, dict):
                read_only = bool(task_state.constraints.get("read_only", False))
        elif isinstance(task_state, dict):
            c_dict = task_state.get("constraints", {})
            if isinstance(c_dict, dict):
                read_only = bool(c_dict.get("read_only", False))

        return ConstraintContext(
            constraints=c_list,
            safety_rules=s_list,
            read_only=read_only,
            requires_confirmation_for=requires_conf,
        )

    def _assemble_recovery_context(
        self,
        task_state: Union[CanonicalTaskState, Dict[str, Any]],
    ) -> RecoveryContext:
        if isinstance(task_state, CanonicalTaskState):
            in_rec = (task_state.status == TaskStateEnum.RECOVERING.value)
            retry = task_state.retry_count
            rec_state = task_state.recovery_state or {}
            reason = rec_state.get("failure_reason") or rec_state.get("last_error")
            strategy = rec_state.get("recovery_strategy") or rec_state.get("strategy")
        else:
            in_rec = (task_state.get("status") == TaskStateEnum.RECOVERING.value)
            retry = int(task_state.get("retry_count", 0))
            rec_state = task_state.get("recovery_state", {})
            reason = rec_state.get("failure_reason") or rec_state.get("last_error")
            strategy = rec_state.get("recovery_strategy") or rec_state.get("strategy")

        return RecoveryContext(
            in_recovery=in_rec,
            failure_reason=reason,
            recovery_strategy=strategy,
            retry_count=retry,
            max_retries=3,
        )

    @staticmethod
    def log_context_telemetry(context: DecisionContext) -> Dict[str, Any]:
        """
        Reports context category sizes, element count, and token estimates.
        GUARANTEE: Does NOT log raw text, form inputs, passwords, or PII.
        """
        category_sizes = context.get_category_sizes()
        token_estimates = context.estimate_tokens()

        telemetry_data = {
            "assembly_id": context.assembly_id,
            "decision_cycle": context.decision_cycle,
            "observation_id": context.observation_context.observation_id,
            "observation_type": context.observation_context.observation_type,
            "element_count": len(context.observation_context.candidate_elements),
            "category_sizes_chars": category_sizes,
            "estimated_tokens": token_estimates,
            "in_recovery": context.recovery_context.in_recovery,
            "retry_count": context.recovery_context.retry_count,
        }

        logger.info(
            "Context assembled: assembly_id=%s, obs_id=%s, elements=%d, total_chars=%d, est_tokens=%d",
            context.assembly_id,
            context.observation_context.observation_id,
            len(context.observation_context.candidate_elements),
            sum(category_sizes.values()),
            token_estimates["total_est_tokens"],
        )

        return telemetry_data


__all__ = [
    "ContextAssembler",
    "_scope_element_id",
]
