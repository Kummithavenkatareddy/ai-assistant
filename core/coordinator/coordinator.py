"""
Canonical Coordinator Runtime for Sam V2.

The Coordinator orchestrates user turns, session continuity, fast routing,
plan validation, DAG submission to DeterministicScheduler, cancellation,
and confirmation resolution.

INVARIANTS:
1. LLM never owns scheduling.
2. Coordinator never directly executes tools.
3. Planner never directly executes tools.
4. DeterministicScheduler remains the sole task lifecycle authority.
5. ToolCallingLayer remains the sole tool invocation boundary.
6. ModelResourceManager remains the sole model inference admission authority.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from typing import Optional, Dict, Any, Callable, List

from core.coordinator.interfaces import ICoordinator
from core.coordinator.results import CoordinatorTurnResult
from core.coordinator.router import FastRouter, RoutingDecision, CONFIRMATION_AFFIRMATIVE, CONFIRMATION_NEGATIVE
from core.planner.interfaces import IPlanner
from core.planner.schemas import PlannedTask, PlannerOutput
from core.planner.validator import PlanValidator, PlanValidationError
from core.session.manager import SessionManager
from core.session.context import SessionContext, TurnContext
from core.scheduler.scheduler import DeterministicScheduler
from core.task_graph.task import Task
from core.task_graph.task_graph import TaskGraph
from core.task_graph.states import TaskStatus
from core.system_events.event import SystemEvent
from core.system_events.event_types import SystemEventType
from execution.tools.registry import ToolRegistry
from models.resource_manager.interfaces import IModelResourceManager
from models.resource_manager.requests import ModelRequest, ModelRole, ModelPriority

logger = logging.getLogger("SAM.V2.Coordinator")


class Coordinator(ICoordinator):
    """
    Authoritative conversational orchestrator for Sam V2.
    """

    def __init__(
        self,
        scheduler: DeterministicScheduler,
        model_manager: IModelResourceManager,
        planner: IPlanner,
        session_manager: Optional[SessionManager] = None,
        tool_registry: Optional[ToolRegistry] = None,
        validator: Optional[PlanValidator] = None,
        router: Optional[FastRouter] = None,
        event_sink: Optional[Callable[[SystemEvent], None]] = None,
        executive_agent: Optional[Any] = None,
    ):
        self.scheduler = scheduler
        self.model_manager = model_manager
        self.planner = planner
        self.session_manager = session_manager or SessionManager()
        self.tool_registry = tool_registry
        self.validator = validator or PlanValidator(tool_registry=tool_registry)
        self.router = router or FastRouter(model_manager=model_manager)
        self.event_sink = event_sink
        self._executive_agent = executive_agent
        if executive_agent is not None and hasattr(executive_agent, "set_scheduler"):
            executive_agent.set_scheduler(self.scheduler)
        self._lock = threading.RLock()

    @property
    def executive_agent(self) -> Optional[Any]:
        return self._executive_agent

    @executive_agent.setter
    def executive_agent(self, agent: Optional[Any]) -> None:
        self._executive_agent = agent
        if agent is not None and hasattr(agent, "set_scheduler") and self.scheduler is not None:
            agent.set_scheduler(self.scheduler)

    def handle_turn(
        self,
        user_input: str,
        session_id: Optional[str] = None,
        wait_for_completion: bool = True,
        timeout: Optional[float] = None,
    ) -> CoordinatorTurnResult:
        """
        Receives user turn, inspects session context, classifies interaction,
        routes to fast-path or heavy planner, submits TaskGraph to scheduler,
        and synthesizes response without blocking subsequent turns.
        """
        sid = session_id or self.session_manager.active_session_id
        session = self.session_manager.get_or_create_session(sid)
        turn = self.session_manager.start_turn(user_input, session_id=sid)

        self._emit_event(SystemEventType.TURN_RECEIVED, session, turn, {"user_input": user_input})

        # 1. Check if this is a pending confirmation response
        has_pending = len(session.pending_confirmations) > 0
        words = user_input.strip().lower().split()
        if has_pending and len(words) <= 3:
            is_aff = any(w in CONFIRMATION_AFFIRMATIVE for w in words)
            is_neg = any(w in CONFIRMATION_NEGATIVE for w in words)

            if is_aff or is_neg:
                if len(session.pending_confirmations) > 1:
                    resp_text = "Multiple actions are waiting for confirmation. Please specify which action you mean."
                    self.session_manager.complete_turn(turn.turn_id, response_text=resp_text, session_id=sid)
                    return CoordinatorTurnResult(
                        turn_id=turn.turn_id,
                        session_id=sid,
                        status="AMBIGUOUS",
                        response_text=resp_text,
                    )
                # Exactly one confirmation pending
                approved = is_aff
                target_gid = session.active_graph_ids[0] if session.active_graph_ids else None
                success = self.confirm(approved=approved, session_id=sid)

                if approved:
                    if wait_for_completion and target_gid:
                        ev = self.scheduler._graph_events.get(target_gid)
                        if ev:
                            ev.wait(timeout=timeout or 5.0)
                        g_result = self.scheduler._graph_results.get(target_gid)
                        if g_result:
                            self.session_manager.unregister_graph(sid, target_gid)
                            synth = self._synthesize_response(g_result.task_results)
                            resp_text = f"Confirmed. Proceeding with action.\n{synth}" if synth else "Confirmed. Proceeding with action."
                            status = "SUCCESS" if g_result.is_success else "FAILED"
                            self.session_manager.complete_turn(turn.turn_id, response_text=resp_text, graph_id=target_gid, session_id=sid)
                            return CoordinatorTurnResult(
                                turn_id=turn.turn_id,
                                session_id=sid,
                                status=status,
                                response_text=resp_text,
                                graph_id=target_gid,
                                task_results=g_result.task_results,
                            )
                    resp_text = "Confirmed. Proceeding with action."
                    status = "SUCCESS" if success else "FAILED"
                else:
                    resp_text = "Action cancelled as requested."
                    status = "CANCELLED"

                self.session_manager.complete_turn(turn.turn_id, response_text=resp_text, session_id=sid)
                return CoordinatorTurnResult(
                    turn_id=turn.turn_id,
                    session_id=sid,
                    status=status,
                    response_text=resp_text,
                )

        # 2. Check explicit cancellation
        self._emit_event(SystemEventType.ROUTING_STARTED, session, turn, {})
        has_active_tasks = len(session.active_graph_ids) > 0
        decision = self.router.route(
            user_input=user_input,
            has_pending_confirmation=has_pending,
            has_active_tasks=has_active_tasks,
            session_id=sid,
        )
        self._emit_event(SystemEventType.ROUTING_COMPLETED, session, turn, {"decision": decision.value})

        if decision == RoutingDecision.CANCELLATION:
            if not session.active_graph_ids:
                resp_text = "There are no active tasks to cancel."
                self.session_manager.complete_turn(turn.turn_id, response_text=resp_text, session_id=sid)
                return CoordinatorTurnResult(
                    turn_id=turn.turn_id,
                    session_id=sid,
                    status="CANCELLED",
                    response_text=resp_text,
                )

            if len(session.active_graph_ids) > 1:
                resp_text = "Multiple tasks are currently executing. Please specify which task to cancel."
                self.session_manager.complete_turn(turn.turn_id, response_text=resp_text, session_id=sid)
                return CoordinatorTurnResult(
                    turn_id=turn.turn_id,
                    session_id=sid,
                    status="AMBIGUOUS",
                    response_text=resp_text,
                )

            # Exactly one active graph -> cancel deterministically
            target_graph_id = session.active_graph_ids[0]
            self.cancel(target=target_graph_id, session_id=sid)
            resp_text = "Cancelled the active task."
            self.session_manager.complete_turn(turn.turn_id, response_text=resp_text, session_id=sid)
            return CoordinatorTurnResult(
                turn_id=turn.turn_id,
                session_id=sid,
                status="CANCELLED",
                response_text=resp_text,
                graph_id=target_graph_id,
            )

        # 3. Fast Action: Direct single-command execution via single-node TaskGraph
        if decision == RoutingDecision.FAST_ACTION:
            fast_info = self.router.create_fast_task(user_input)
            if fast_info:
                tool_name = fast_info["tool_name"]
                tool_args = fast_info["tool_args"]

                perm_level = "NORMAL"
                if self.tool_registry and hasattr(self.tool_registry, "get"):
                    tool_obj = self.tool_registry.get(tool_name)
                    if tool_obj and hasattr(tool_obj, "permission_level"):
                        perm_level = tool_obj.permission_level.value if hasattr(tool_obj.permission_level, "value") else str(tool_obj.permission_level)

                task = Task(
                    task_id=f"task_{uuid.uuid4().hex[:8]}",
                    goal=fast_info["goal"],
                    tool_name=tool_name,
                    tool_arguments=tool_args,
                    priority=50,
                    permission_level=perm_level,
                    session_id=sid,
                )
                graph = TaskGraph(graph_id=f"graph_{uuid.uuid4().hex[:8]}", session_id=sid)
                graph.add_task(task)
            else:
                decision = RoutingDecision.PLANNING_PATH

        # 4. Fast Path: Conversational turn or simple query
        if decision == RoutingDecision.FAST_PATH:
            # Check if this is a conversational request without action tools
            # Request FAST_LOCAL model for direct response
            req = ModelRequest(
                session_id=sid,
                model_role=ModelRole.FAST_LOCAL,
                priority=ModelPriority.USER_INTERACTION,
                prompt=user_input,
                system_prompt="You are Sam, a helpful and concise desktop AI assistant.",
                timeout=15.0,
            )
            m_res = self.model_manager.execute_request(req)
            resp_text = m_res.output if m_res.success else "I am here. How can I help you?"

            self._emit_event(SystemEventType.RESPONSE_READY, session, turn, {"response": resp_text})
            self.session_manager.complete_turn(turn.turn_id, response_text=resp_text, session_id=sid)
            return CoordinatorTurnResult(
                turn_id=turn.turn_id,
                session_id=sid,
                status="CHAT",
                response_text=resp_text,
            )

        # 5. Planning Path: Multi-task decomposition & execution
        if decision == RoutingDecision.PLANNING_PATH:
            self._emit_event(SystemEventType.PLAN_REQUESTED, session, turn, {"goal": user_input})
            try:
                plan = self.planner.plan(session_context=session, turn=turn, goal=user_input)
                self._emit_event(SystemEventType.PLAN_CREATED, session, turn, {"plan_id": plan.plan_id, "tasks": len(plan.tasks)})
            except Exception as e:
                self._emit_event(SystemEventType.PLAN_REJECTED, session, turn, {"error": str(e)})
                resp_text = f"Could not create an execution plan: {e}"
                self.session_manager.complete_turn(turn.turn_id, response_text=resp_text, session_id=sid)
                return CoordinatorTurnResult(
                    turn_id=turn.turn_id,
                    session_id=sid,
                    status="FAILED",
                    response_text=resp_text,
                )

            # Validate plan and construct TaskGraph
            try:
                graph = self.validator.validate(plan)
            except PlanValidationError as e:
                self._emit_event(SystemEventType.PLAN_REJECTED, session, turn, {"error": str(e)})
                resp_text = f"Plan validation failed: {e}"
                self.session_manager.complete_turn(turn.turn_id, response_text=resp_text, session_id=sid)
                return CoordinatorTurnResult(
                    turn_id=turn.turn_id,
                    session_id=sid,
                    status="FAILED",
                    response_text=resp_text,
                )

        # Register graph in session
        self.session_manager.register_graph(sid, graph.graph_id)
        self._emit_event(SystemEventType.GRAPH_SUBMITTED, session, turn, {"graph_id": graph.graph_id, "tasks": len(graph)})

        # Submit graph to scheduler (evaluates dependencies and checks confirmation)
        self.scheduler.submit_graph(graph)

        # Check if any tasks require confirmation immediately
        waiting_tasks = [
            t for t in graph.get_all_tasks()
            if t.status == TaskStatus.WAITING_FOR_CONFIRMATION
        ]

        if waiting_tasks:
            first_waiting = waiting_tasks[0]
            conf_id = self.session_manager.add_pending_confirmation(
                session_id=sid,
                task_id=first_waiting.task_id,
                graph_id=graph.graph_id,
                action_name=first_waiting.tool_name or first_waiting.goal,
                details=first_waiting.tool_arguments,
            )
            resp_text = f"The action '{first_waiting.goal or first_waiting.tool_name}' requires your confirmation before proceeding. Do you confirm?"
            self.session_manager.complete_turn(turn.turn_id, response_text=resp_text, graph_id=graph.graph_id, session_id=sid)
            return CoordinatorTurnResult(
                turn_id=turn.turn_id,
                session_id=sid,
                status="CONFIRMATION_REQUIRED",
                response_text=resp_text,
                graph_id=graph.graph_id,
                pending_confirmation={"confirmation_id": conf_id, "task_id": first_waiting.task_id},
            )

        if not wait_for_completion:
            # Non-blocking async execution
            resp_text = f"Started executing {len(graph)} tasks."
            self.session_manager.complete_turn(turn.turn_id, response_text=resp_text, graph_id=graph.graph_id, session_id=sid)
            return CoordinatorTurnResult(
                turn_id=turn.turn_id,
                session_id=sid,
                status="SUCCESS",
                response_text=resp_text,
                graph_id=graph.graph_id,
            )

        # Synchronous execution: wait for graph completion or runtime confirmation
        event = self.scheduler._graph_events.get(graph.graph_id)
        start_wait = time.time()
        while event and not event.is_set():
            waiting_tasks = [
                t for t in graph.get_all_tasks()
                if t.status == TaskStatus.WAITING_FOR_CONFIRMATION
            ]
            if waiting_tasks:
                first_waiting = waiting_tasks[0]
                conf_id = self.session_manager.add_pending_confirmation(
                    session_id=sid,
                    task_id=first_waiting.task_id,
                    graph_id=graph.graph_id,
                    action_name=first_waiting.tool_name or first_waiting.goal,
                    details=first_waiting.tool_arguments,
                )
                resp_text = f"The action '{first_waiting.goal or first_waiting.tool_name}' requires your confirmation before proceeding. Do you confirm?"
                self.session_manager.complete_turn(turn.turn_id, response_text=resp_text, graph_id=graph.graph_id, session_id=sid)
                return CoordinatorTurnResult(
                    turn_id=turn.turn_id,
                    session_id=sid,
                    status="CONFIRMATION_REQUIRED",
                    response_text=resp_text,
                    graph_id=graph.graph_id,
                    pending_confirmation={"confirmation_id": conf_id, "task_id": first_waiting.task_id},
                )
            if timeout and (time.time() - start_wait) > timeout:
                self.scheduler.cancel_graph(graph.graph_id, reason=f"Graph execution timed out after {timeout}s.")
                break
            event.wait(timeout=0.05)

        g_result = self.scheduler._graph_results.get(graph.graph_id)

        # Clean up active graph tracking
        self.session_manager.unregister_graph(sid, graph.graph_id)
        self._emit_event(SystemEventType.GRAPH_COMPLETED, session, turn, {"graph_id": graph.graph_id, "status": g_result.status})

        # Record tool results into session history
        for tid, a_res in g_result.task_results.items():
            self.session_manager.record_tool_result(
                session_id=sid,
                tool_name=a_res.action,
                output=a_res.output,
                status="success" if a_res.is_success else "failure",
            )

        # Synthesize response from task-level results
        resp_text = self._synthesize_response(g_result.task_results)
        self._emit_event(SystemEventType.RESPONSE_READY, session, turn, {"response": resp_text})
        self.session_manager.complete_turn(turn.turn_id, response_text=resp_text, graph_id=graph.graph_id, session_id=sid)

        overall_status = "SUCCESS" if g_result.is_success else ("CANCELLED" if g_result.is_cancelled else "FAILED")

        return CoordinatorTurnResult(
            turn_id=turn.turn_id,
            session_id=sid,
            status=overall_status,
            response_text=resp_text,
            graph_id=graph.graph_id,
            task_results=g_result.task_results,
        )

    def cancel(
        self,
        target: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> bool:
        """
        Explicitly cancels active tasks or graphs deterministically.
        """
        sid = session_id or self.session_manager.active_session_id
        session = self.session_manager.get_session(sid)
        if not session:
            return False

        if target:
            # Check if target is a graph or a task
            if target in session.active_graph_ids:
                success = self.scheduler.cancel_graph(target, reason="User requested cancellation")
                self.session_manager.unregister_graph(sid, target)
                return success
            # Otherwise attempt task cancellation
            return self.scheduler.cancel_task(target, reason="User requested cancellation")

        # Cancel all active graphs for this session
        with self._lock:
            for gid in list(session.active_graph_ids):
                self.scheduler.cancel_graph(gid, reason="User requested cancellation")
                self.session_manager.unregister_graph(sid, gid)
            return True

    def confirm(
        self,
        approved: bool,
        confirmation_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> bool:
        """
        Resolves a pending task confirmation deterministically.
        """
        sid = session_id or self.session_manager.active_session_id
        conf_info = self.session_manager.get_active_confirmation(sid, confirmation_id)
        if not conf_info:
            return False

        task_id = conf_info["task_id"]
        # Clear confirmation record
        self.session_manager.resolve_confirmation(sid, confirmation_id)

        if approved:
            return self.scheduler.confirm_task(task_id)
        else:
            return self.scheduler.cancel_task(task_id, reason="User rejected confirmation")

    def _synthesize_response(self, task_results: Dict[str, Any]) -> str:
        """
        Synthesizes a clear, structured summary preserving per-task results.
        """
        if not task_results:
            return "Task finished without output."

        lines = []
        for tid, a_res in task_results.items():
            name = a_res.action or tid
            if a_res.is_success:
                lines.append(f"- {name}: completed successfully.")
            elif a_res.is_cancelled:
                lines.append(f"- {name}: was cancelled.")
            else:
                lines.append(f"- {name}: failed ({a_res.message or a_res.error or 'error'}).")

        return "\n".join(lines)

    def _emit_event(
        self,
        event_type: SystemEventType,
        session: SessionContext,
        turn: TurnContext,
        payload: Dict[str, Any],
    ) -> None:
        """Emits an observable SystemEvent notification without recursion."""
        if not self.event_sink:
            return

        event = SystemEvent.create(
            event_type=event_type,
            payload=payload,
            session_id=session.session_id,
            turn_id=turn.turn_id,
            source="Coordinator",
        )
        try:
            self.event_sink(event)
        except Exception as e:
            logger.debug(f"[Coordinator] Event sink error: {e}")
