"""
Task Context Inspection, Workflow Continuation & Command Ownership Controller.
orchestration/lifecycle/context_controller.py
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from interaction.routing.layer1_router import normalize_addressing
from core.task_context import TaskContext
from workflows.base.state_machine import BaseWorkflowStateMachine
from logs.logger import logger
from orchestration.decision_models import ExecutionMode, ExecutionRoute


class TaskContextController:
    """Subordinate controller managing active TaskContext & ownership arbitration."""

    def __init__(self, *, get_pending_manager: Callable[[], Any]) -> None:
        self._get_pending_manager = get_pending_manager

    def get_active_task_context(self, session_id: Optional[str] = None) -> Optional[TaskContext]:
        pim = self._get_pending_manager()
        active_pending = pim.get_active()
        if not active_pending:
            return None
        if session_id and getattr(active_pending, "session_id", None) and active_pending.session_id != session_id:
            return None
        task_ctx = TaskContext.from_pending_interaction(active_pending)
        if not task_ctx.is_valid:
            logger.info(f"[ContextController] Active task context {task_ctx.task_id} invalid/expired; releasing.")
            pim.clear()
            return None
        return task_ctx

    def inspect_active_task(
        self,
        task_context: Optional[TaskContext] = None,
        session_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        ctx = task_context or self.get_active_task_context(session_id=session_id)
        if ctx is None:
            return {
                "active_task_id": None,
                "task_type": None,
                "current_state": "NONE",
                "waiting_for": None,
                "is_valid": False,
                "can_resume": False,
                "has_ownership_expired": False,
                "execution_route": None,
                "execution_mode": None,
                "missing_slots": [],
                "required_slots": [],
                "session_id": session_id or "default_session",
            }
        return {
            "active_task_id": ctx.task_id or ctx.goal_id,
            "goal_id": ctx.goal_id,
            "task_type": ctx.task_type or ctx.action,
            "current_state": ctx.current_state,
            "waiting_for": ctx.waiting_for or (ctx.missing_slots[0] if ctx.missing_slots else None),
            "is_valid": ctx.is_valid,
            "can_resume": ctx.can_resume,
            "has_ownership_expired": ctx.is_expired,
            "execution_route": ctx.execution_route or ExecutionRoute.WORKFLOW.value,
            "execution_mode": ctx.execution_mode or ExecutionMode.PLANNED.value,
            "missing_slots": list(ctx.missing_slots),
            "required_slots": list(ctx.required_slots),
            "session_id": ctx.session_id,
            "created_at": ctx.created_at,
            "last_activity": ctx.last_activity,
            "expires_at": ctx.expires_at,
        }

    def should_supersede(
        self,
        new_input: str,
        task_context: Optional[TaskContext] = None,
        fast_res: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str]:
        ctx = task_context or self.get_active_task_context()
        if ctx is None or not ctx.is_valid:
            return True, "NO_VALID_ACTIVE_TASK"
        clean = (new_input or "").strip()
        lower = clean.lower().rstrip(".!?")
        if lower in ("cancel", "abort", "never mind", "stop", "forget it", "quit", "exit"):
            return True, "USER_CANCELLATION"
        is_cmd, cmd_reason, _ = self.is_new_command(clean, fast_res=fast_res)
        if is_cmd:
            return True, f"NEW_COMMAND_{cmd_reason}"
        belongs, _, match_reason = self.evaluate_task_ownership(clean, ctx)
        if belongs:
            return False, f"VALID_CONTINUATION_{match_reason}"
        return True, "UNRELATED_INPUT"

    def restore_task_context(self, task_context: TaskContext) -> None:
        if not task_context.is_valid:
            logger.warning(f"[ContextController] Refusing to restore expired task context {task_context.task_id}.")
            return
        self._get_pending_manager().register(task_context.to_pending_interaction())

    def continue_workflow(self, workflow: BaseWorkflowStateMachine, user_input: str) -> Dict[str, Any]:
        if workflow.is_terminal:
            return {"status": "TERMINAL", "message": f"Workflow {workflow.workflow_id} is already terminal."}
        res = workflow.process_input(user_input)
        pim = self._get_pending_manager()
        if workflow.is_terminal:
            if workflow.current_state == "COMPLETED":
                pim.resolve(workflow.goal_id)
            else:
                pim.cancel(workflow.goal_id)
        elif workflow.prompt_question:
            pim.register(workflow.to_pending_interaction())
        return res

    def resume_workflow(self, workflow: BaseWorkflowStateMachine) -> None:
        workflow.resume()
        if workflow.prompt_question and not workflow.is_terminal:
            self._get_pending_manager().register(workflow.to_pending_interaction())

    @staticmethod
    def classify_command_signal(clean: str) -> Dict[str, Any]:
        try:
            from orchestration.fast_path.whatsapp_parser import parse_whatsapp_intent
            from orchestration.fast_path.rule_engine import RuleEngine
            from interaction.routing.layer1_router import get_layer1_intent_router, InteractionType

            wa = parse_whatsapp_intent(clean)
            if wa and not wa.get("error"):
                act = wa.get("action", "whatsapp_send")
                return {
                    "classification": "ACTION",
                    "intent_type": act,
                    "required_resources": ["WHATSAPP", "DESKTOP_INPUT"],
                    "plan": [{"action": act, **wa}],
                }
            rule_hit = RuleEngine().match(clean)
            if rule_hit:
                act = rule_hit.action
                res_list = ["SPOTIFY"] if "spotify" in act else (["BROWSER"] if "browser" in act else ["DESKTOP_INPUT"])
                return {
                    "classification": "ACTION",
                    "intent_type": act,
                    "required_resources": res_list,
                    "plan": [{"action": act, "target": rule_hit.target, **dict(rule_hit.parameters or {})}],
                }
            l1_dec = get_layer1_intent_router().classify(clean)
            if l1_dec.interaction_type == InteractionType.CHAT:
                return {"classification": "CHAT", "intent_type": "chat_query", "required_resources": [], "plan": []}
            if l1_dec.interaction_type == InteractionType.TASK:
                return {"classification": "ACTION", "intent_type": "task", "required_resources": [], "plan": []}
        except Exception:
            pass
        return {"classification": "COMPLEX", "intent_type": "unknown", "required_resources": [], "plan": []}

    def is_new_command(self, input_text: str, fast_res: Optional[Dict[str, Any]] = None) -> Tuple[bool, str, Dict[str, Any]]:
        if not input_text or not input_text.strip():
            return False, "EMPTY_INPUT", {}
        clean = normalize_addressing(input_text).strip()
        lower = clean.lower().rstrip(".!?")
        if fast_res is None:
            fast_res = self.classify_command_signal(clean)
        intent_type = fast_res.get("intent_type", "unknown")

        if intent_type in (
            "open_app", "spotify_compound_play", "spotify_search", "spotify_play",
            "spotify_next", "spotify_prev", "spotify_pause", "spotify_resume",
            "browser_open", "system_action",
        ):
            return True, f"FAST_ROUTER_{intent_type.upper()}", fast_res
        if intent_type == "whatsapp_send":
            plan = fast_res.get("plan", [])
            if plan and (plan[0].get("contact") or plan[0].get("message")):
                return True, "FAST_ROUTER_WHATSAPP_SEND", fast_res
        if intent_type == "chat_query":
            return True, "FAST_ROUTER_CHAT_QUERY", fast_res
        if re.match(r"^(?:open|launch|start|close|play|search\s+for|search|browse|run|switch\s+to|calculate)\s+\S+", lower):
            return True, "COMMAND_VERB_PREFIX", fast_res
        if any(conn in lower for conn in (" and play ", " and search ", " and launch ", " and open ")):
            return True, "COMPOUND_COMMAND_CHAIN", fast_res
        return False, "NOT_A_COMMAND", fast_res

    def evaluate_task_ownership(
        self,
        input_text: str,
        task_context: Optional[Any] = None,
        base_date: Optional[Any] = None,
    ) -> Tuple[bool, Dict[str, Any], str]:
        if task_context is None:
            return False, {}, "NO_ACTIVE_TASK"
        if getattr(task_context, "is_expired", False) or getattr(task_context, "resolved", False):
            return False, {}, "TASK_EXPIRED_OR_RESOLVED"
        status = getattr(task_context, "status", "") or getattr(task_context, "current_state", "")
        if status in ("RESOLVED", "CANCELLED", "COMPLETED", "SUCCEEDED", "FAILED", "SESSION_ENDED", "EXPIRED"):
            return False, {}, f"TASK_{status}"

        from interaction.routing.task_ownership import get_task_ownership_resolver, OwnershipDecision
        res = get_task_ownership_resolver().resolve_ownership(
            input_text=input_text,
            active_candidates=[task_context],
            base_date=base_date,
        )
        if res.decision == OwnershipDecision.CONTINUE_TASK:
            return True, res.filled_slots, res.reason
        if res.decision == OwnershipDecision.CANCEL_TASK:
            return False, {}, "CANCEL"
        if res.decision == OwnershipDecision.NEW_TASK:
            return False, {}, res.reason
        if res.decision == OwnershipDecision.CLARIFICATION_REQUIRED:
            return False, {}, "CLARIFICATION_REQUIRED"
        return False, {}, "NO_SLOT_MATCH"

    def decompose_compound_command(self, command: str) -> List[Dict[str, Any]]:
        clean = normalize_addressing(command).strip()
        lower = clean.lower()
        splitters = [
            (" and then ", True),
            (", then ", True),
            (" then ", True),
            (" followed by ", True),
            (" after that ", True),
        ]
        parts = None
        is_sequential = True
        for sep, seq in splitters:
            if sep in lower:
                idx = lower.find(sep)
                p1, p2 = clean[:idx].strip(), clean[idx + len(sep):].strip()
                if p1 and p2:
                    parts = [p1, p2]
                    is_sequential = seq
                    break
        if not parts and " and " in lower:
            if not any(lower.startswith(prefix) for prefix in (
                "open spotify and play", "launch spotify and play", "open chrome and search", "open browser and search"
            )):
                idx = lower.find(" and ")
                p1, p2 = clean[:idx].strip(), clean[idx + 5:].strip()
                if p1 and p2:
                    parts = [p1, p2]
                    is_sequential = False
        if not parts:
            fast_res = self.classify_command_signal(clean)
            return [{
                "command": clean,
                "intent_type": fast_res.get("intent_type", "unknown"),
                "classification": fast_res.get("classification", "ACTION"),
                "required_resources": fast_res.get("required_resources", []),
                "plan": fast_res.get("plan", []),
                "dependencies": [],
            }]
        subtasks = []
        prev_tid = None
        for i, part in enumerate(parts):
            fast_res = self.classify_command_signal(part)
            deps = [prev_tid] if (is_sequential and prev_tid) else []
            temp_id = f"subtask_{i+1}"
            subtasks.append({
                "subtask_id": temp_id,
                "command": part,
                "intent_type": fast_res.get("intent_type", "unknown"),
                "classification": fast_res.get("classification", "ACTION"),
                "required_resources": fast_res.get("required_resources", []),
                "plan": fast_res.get("plan", []),
                "dependencies": deps,
            })
            prev_tid = temp_id
        return subtasks
