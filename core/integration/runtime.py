"""
Canonical V2 Integration Runtime for Sam Desktop AI Assistant.

Provides an isolated composition harness combining REAL V2 components:
- SessionManager & SessionContext
- FastRouter
- Coordinator
- Planner
- PlanValidator
- TaskGraph
- DeterministicScheduler
- ModelResourceManager
- ToolCallingLayer
- ToolRegistry

Preserves all architectural invariants:
- Scheduler is sole task lifecycle authority.
- ToolCallingLayer is sole tool execution boundary.
- ModelResourceManager is sole model access path.
- LLMs never schedule tasks directly and never execute tools directly.
- Zero production cutover; legacy modules remain untouched.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List, Callable

from core.session.manager import SessionManager
from core.session.context import SessionContext, TurnContext
from core.coordinator.router import FastRouter, RoutingDecision
from core.coordinator.coordinator import Coordinator
from core.coordinator.results import CoordinatorTurnResult
from core.planner.interfaces import IPlanner
from core.planner.planner import Planner
from core.planner.validator import PlanValidator
from core.task_graph.task import Task
from core.task_graph.task_graph import TaskGraph
from core.task_graph.states import TaskStatus
from core.scheduler.scheduler import DeterministicScheduler
from core.scheduler.models import GraphExecutionResult
from core.resources.resource_manager import ResourceManager
from core.system_events.event import SystemEvent
from core.system_events.event_types import SystemEventType
from contracts.action_result import ActionResult
from execution.tools.registry import ToolRegistry
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.builtins import create_default_tool_registry
from models.resource_manager.interfaces import IModelResourceManager
from models.resource_manager.manager import ModelResourceManager
from models.resource_manager.policies import ModelResourcePolicyConfig, ModelConcurrencyPolicy
from models.resource_manager.requests import ModelRole
from models.resource_manager.providers import MockModelProvider

logger = logging.getLogger("SAM.V2.IntegrationRuntime")


@dataclass
class IntegrationTurnResult:
    """Structured result returned by the V2IntegrationRuntime for each turn."""
    session_id: str
    turn_id: str
    graph_id: Optional[str] = None
    status: str = "UNKNOWN"
    response_text: str = ""
    task_results: Dict[str, ActionResult] = field(default_factory=dict)
    pending_confirmation: Optional[Dict[str, Any]] = None
    events: List[SystemEvent] = field(default_factory=list)
    duration_ms: float = 0.0
    trace: str = ""

    @property
    def is_success(self) -> bool:
        return self.status in ("SUCCESS", "CHAT")

    @property
    def is_failure(self) -> bool:
        return self.status == "FAILED"

    @property
    def is_cancelled(self) -> bool:
        return self.status == "CANCELLED"

    @property
    def requires_confirmation(self) -> bool:
        return self.status == "CONFIRMATION_REQUIRED"


def create_default_integration_model_manager(
    fast_response: str = "Fast model output",
    heavy_response: str = "Heavy model output",
) -> ModelResourceManager:
    """Factory creating an isolated ModelResourceManager for integration tests."""
    config = ModelResourcePolicyConfig(policies={
        ModelRole.FAST_LOCAL: ModelConcurrencyPolicy(
            model_role=ModelRole.FAST_LOCAL,
            max_concurrent_leases=2,
            max_queue_depth=32,
            default_timeout_seconds=5.0,
        ),
        ModelRole.HEAVY_LOCAL: ModelConcurrencyPolicy(
            model_role=ModelRole.HEAVY_LOCAL,
            max_concurrent_leases=1,
            max_queue_depth=16,
            default_timeout_seconds=10.0,
        ),
        ModelRole.CLOUD: ModelConcurrencyPolicy(
            model_role=ModelRole.CLOUD,
            max_concurrent_leases=5,
            max_queue_depth=32,
            default_timeout_seconds=10.0,
        ),
    })
    providers = {
        ModelRole.FAST_LOCAL: MockModelProvider(
            model_role=ModelRole.FAST_LOCAL,
            default_response=fast_response,
        ),
        ModelRole.HEAVY_LOCAL: MockModelProvider(
            model_role=ModelRole.HEAVY_LOCAL,
            default_response=heavy_response,
        ),
        ModelRole.CLOUD: MockModelProvider(
            model_role=ModelRole.CLOUD,
            default_response="Cloud model output",
        ),
    }
    return ModelResourceManager(config=config, providers=providers)


class V2IntegrationRuntime:
    """
    Authoritative end-to-end integration composition harness for Sam V2.
    Wired strictly with real V2 architecture components.
    """

    def __init__(
        self,
        tool_registry: Optional[ToolRegistry] = None,
        tool_calling_layer: Optional[ToolCallingLayer] = None,
        resource_manager: Optional[ResourceManager] = None,
        model_manager: Optional[IModelResourceManager] = None,
        scheduler: Optional[DeterministicScheduler] = None,
        session_manager: Optional[SessionManager] = None,
        validator: Optional[PlanValidator] = None,
        planner: Optional[IPlanner] = None,
        router: Optional[FastRouter] = None,
        max_workers: int = 4,
    ) -> None:
        self._lock = threading.RLock()
        self.events: List[SystemEvent] = []

        def _event_sink(event: SystemEvent) -> None:
            with self._lock:
                self.events.append(event)

        # 1. Tool Registry and Execution Layer
        self.tool_registry = tool_registry or create_default_tool_registry()
        self.tool_calling_layer = tool_calling_layer or ToolCallingLayer(
            registry=self.tool_registry,
        )

        # 2. Resource Manager
        self.resource_manager = resource_manager or ResourceManager.get_instance()

        # 3. Model Resource Manager
        self.model_manager = model_manager or create_default_integration_model_manager()

        # 4. Deterministic Scheduler
        self.scheduler = scheduler or DeterministicScheduler(
            tool_calling_layer=self.tool_calling_layer,
            resource_manager=self.resource_manager,
            max_workers=max_workers,
            event_sink=_event_sink,
        )

        # 5. Session Context Manager
        self.session_manager = session_manager or SessionManager()

        # 6. Plan Validator
        self.validator = validator or PlanValidator(tool_registry=self.tool_registry)

        # 7. Planner
        self.planner = planner or Planner(
            model_manager=self.model_manager,
            tool_registry=self.tool_registry,
            validator=self.validator,
        )

        # 8. Fast Router
        self.router = router or FastRouter(model_manager=self.model_manager)

        # 9. Top-Level Coordinator
        self.coordinator = Coordinator(
            scheduler=self.scheduler,
            model_manager=self.model_manager,
            planner=self.planner,
            session_manager=self.session_manager,
            tool_registry=self.tool_registry,
            validator=self.validator,
            router=self.router,
            event_sink=_event_sink,
        )

    def create_session(self, session_id: Optional[str] = None) -> SessionContext:
        """Creates or retrieves a session in the session manager."""
        return self.session_manager.get_or_create_session(session_id)

    def submit_user_input(
        self,
        user_input: str,
        session_id: Optional[str] = None,
        wait_for_completion: bool = True,
        timeout: Optional[float] = None,
    ) -> IntegrationTurnResult:
        """
        Submits a user utterance through the full V2 pipeline.
        UserInput -> Session -> Coordinator -> Router -> Planner/FastAction -> Scheduler -> TCL -> Tools.
        """
        st = time.time()
        ev_start_idx = len(self.events)

        coord_res = self.coordinator.handle_turn(
            user_input=user_input,
            session_id=session_id,
            wait_for_completion=wait_for_completion,
            timeout=timeout,
        )

        dur_ms = (time.time() - st) * 1000.0
        with self._lock:
            turn_events = list(self.events[ev_start_idx:])

        trace_text = self._build_trace(
            session_id=coord_res.session_id,
            turn_id=coord_res.turn_id,
            user_input=user_input,
            coord_res=coord_res,
            turn_events=turn_events,
            duration_ms=dur_ms,
        )

        return IntegrationTurnResult(
            session_id=coord_res.session_id,
            turn_id=coord_res.turn_id,
            graph_id=coord_res.graph_id,
            status=coord_res.status,
            response_text=coord_res.response_text,
            task_results=coord_res.task_results or {},
            pending_confirmation=coord_res.pending_confirmation,
            events=turn_events,
            duration_ms=dur_ms,
            trace=trace_text,
        )

    def confirm(
        self,
        approved: bool,
        confirmation_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> IntegrationTurnResult:
        """
        Submits a confirmation decision (e.g. 'yes' / 'no') for a pending action.
        """
        answer_text = "yes" if approved else "no"
        return self.submit_user_input(user_input=answer_text, session_id=session_id)

    def cancel_graph(self, graph_id: str, session_id: Optional[str] = None) -> bool:
        """Explicitly cancels an active graph."""
        return self.coordinator.cancel(target=graph_id, session_id=session_id)

    def cancel_task(self, task_id: str) -> bool:
        """Explicitly cancels a specific task."""
        return self.scheduler.cancel_task(task_id, reason="Integration test cancellation")

    def set_model_response(self, role: ModelRole, response: str) -> None:
        """Sets the simulated mock response for a specific model role."""
        if hasattr(self.model_manager, "_providers") and role in self.model_manager._providers:
            provider = self.model_manager._providers[role]
            if hasattr(provider, "default_response"):
                provider.default_response = response

    def get_session(self, session_id: Optional[str] = None) -> Optional[SessionContext]:
        """Returns the session context."""
        sid = session_id or self.session_manager.active_session_id
        return self.session_manager.get_session(sid)

    def get_events(
        self,
        event_type: Optional[SystemEventType] = None,
        session_id: Optional[str] = None,
        turn_id: Optional[str] = None,
    ) -> List[SystemEvent]:
        """Returns buffered events matching the filter criteria."""
        with self._lock:
            matched = []
            for ev in self.events:
                if event_type and ev.event_type != event_type:
                    continue
                if session_id and ev.session_id != session_id:
                    continue
                if turn_id and ev.turn_id != turn_id:
                    continue
                matched.append(ev)
            return matched

    def clear_events(self) -> None:
        """Clears all buffered events."""
        with self._lock:
            self.events.clear()

    def get_trace(
        self,
        session_id: Optional[str] = None,
        turn_id: Optional[str] = None,
    ) -> str:
        """Reconstructs and returns an observable execution trace."""
        with self._lock:
            lines = [f"=== V2 RUNTIME TRACE (session={session_id or 'all'}, turn={turn_id or 'all'}) ==="]
            for ev in self.events:
                if session_id and ev.session_id != session_id:
                    continue
                if turn_id and ev.turn_id != turn_id:
                    continue
                task_str = f" [task={ev.task_id}]" if ev.task_id else ""
                lines.append(f"[{ev.timestamp:.3f}] {ev.source} -> {ev.event_type.value}{task_str}: {ev.payload}")
            return "\n".join(lines)

    def shutdown(self) -> None:
        """Cleanly shuts down the scheduler executor and cancels running graphs."""
        try:
            self.scheduler._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

    def _build_trace(
        self,
        session_id: str,
        turn_id: str,
        user_input: str,
        coord_res: CoordinatorTurnResult,
        turn_events: List[SystemEvent],
        duration_ms: float,
    ) -> str:
        """Generates a compact, readable diagnostic trace for tests."""
        lines = [
            f"SESSION {session_id}",
            f"TURN {turn_id} (input='{user_input}', status={coord_res.status}, duration={duration_ms:.1f}ms)",
        ]
        if coord_res.graph_id:
            lines.append(f"GRAPH {coord_res.graph_id}")

        if coord_res.task_results:
            for tid, a_res in coord_res.task_results.items():
                st = "COMPLETED" if a_res.is_success else ("CANCELLED" if a_res.is_cancelled else "FAILED")
                lines.append(f"  TASK {tid}")
                lines.append(f"    state: {st}")
                lines.append(f"    tool: {a_res.action or a_res.tool_name}")
                lines.append(f"    output: {a_res.output or a_res.message}")
                if a_res.failure_reason:
                    lines.append(f"    error: {a_res.failure_reason}")

        if coord_res.pending_confirmation:
            lines.append(f"  CONFIRMATION PENDING: {coord_res.pending_confirmation}")

        return "\n".join(lines)
