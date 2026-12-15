"""
Canonical Application Composition Root for Sam V2.

Owns construction and wiring of all canonical runtime components in strict
dependency order without duplicate authority or partial-construction leaks.
Supports:
- Authoritative production composition (``build_runtime()``) binding all
  singletons atomically under ``_runtime_lock``.
- Fully isolated independent runtimes (``build_runtime(isolated=True, db_path=...)``)
  for concurrent multi-runtime tests without mutating global singletons or
  cross-contaminating timeout/approval/task state.
"""

from __future__ import annotations

import os
import itertools
import threading
import uuid
import weakref
from typing import Any, Optional

from logs.logger import logger
from services.config_manager import ConfigManager, set_config_manager
from persistence.task_state_store import TaskStateStore
from security.capability import CapabilitySigner, reset_capability_signer
from security.approval_manager import ApprovalManager, reset_approval_manager
from orchestration.orchestrator import Orchestrator, set_orchestrator
from orchestration.scheduling.scheduler import DeterministicScheduler
from execution.tools.registry import ToolRegistry, build_tool_defaults_resolver, set_tool_registry
from execution.tools.calling_layer import ToolCallingLayer, set_tool_calling_layer
from events.bus import EventBus, set_event_bus
from events.state import RuntimeState
from events.telemetry import TelemetryCollector, get_telemetry_collector
from interaction.input_pipeline import UnifiedInputPipeline, set_unified_pipeline
from interaction.sessions.manager import SessionManager, set_session_manager
from interaction.context.manager import ContextManager, set_context_manager
from interaction.context.assembler import ContextAssembler


class AppRuntime:
    """Explicitly owned container for all canonical application-level components."""

    def __init__(
        self,
        *,
        runtime_id: str,
        config: ConfigManager,
        task_store: TaskStateStore,
        capability_signer: CapabilitySigner,
        approval_manager: ApprovalManager,
        tool_registry: ToolRegistry,
        tool_calling_layer: ToolCallingLayer,
        main_agent: Any,
        planner_agent: Any,
        execution_agent: Any,
        verifier_agent: Any,
        scheduler: DeterministicScheduler,
        orchestrator: Orchestrator,
        pipeline: UnifiedInputPipeline,
        session_manager: Optional[SessionManager] = None,
        context_manager: Optional[ContextManager] = None,
        context_assembler: Optional[ContextAssembler] = None,
        runtime_state: Optional[RuntimeState] = None,
        telemetry: Optional[TelemetryCollector] = None,
        isolated: bool = False,
        agent_runner: Optional[Any] = None,
        event_bus: Optional[EventBus] = None,
    ) -> None:
        self.runtime_id = runtime_id
        self.config = config
        self.task_store = task_store
        self.capability_signer = capability_signer
        self.approval_manager = approval_manager
        self.tool_registry = tool_registry
        self.tool_calling_layer = tool_calling_layer
        self.main_agent = main_agent
        self.planner_agent = planner_agent
        self.execution_agent = execution_agent
        self.verifier_agent = verifier_agent
        self.scheduler = scheduler
        self.orchestrator = orchestrator
        self.pipeline = pipeline
        self.session_manager = session_manager
        self.context_manager = context_manager
        self.context_assembler = context_assembler
        self.runtime_state = runtime_state
        self.telemetry = telemetry
        self.isolated = isolated
        self.agent_runner = agent_runner
        self.event_bus = event_bus
        self._started = False
        self._shutdown = False
        self._state_lock = threading.RLock()
        self.runtime_generation: int = next(_RUNTIME_GEN_COUNTER)

    @property
    def is_started(self) -> bool:
        with self._state_lock:
            return self._started and not self._shutdown

    @property
    def is_shutdown(self) -> bool:
        with self._state_lock:
            return self._shutdown

    def mark_started(self) -> None:
        with self._state_lock:
            self._started = True
            self._shutdown = False

    def mark_shutdown(self) -> None:
        with self._state_lock:
            self._shutdown = True
            self._started = False


_runtime: Optional[AppRuntime] = None
_runtime_lock = threading.RLock()
_ACTIVE_RUNTIMES: "weakref.WeakSet[AppRuntime]" = weakref.WeakSet()
_RUNTIME_GEN_COUNTER = itertools.count(1)


def has_other_active_runtime_for_db(runtime: Optional[AppRuntime], db_path: str) -> bool:
    """Return True if another live (non-shutdown) runtime still uses db_path."""
    target = os.path.abspath(str(db_path))
    with _runtime_lock:
        for peer in list(_ACTIVE_RUNTIMES):
            if peer is runtime or getattr(peer, "is_shutdown", False):
                continue
            peer_store = getattr(peer, "task_store", None)
            peer_db = getattr(peer_store, "db_path", None)
            if peer_db and os.path.abspath(str(peer_db)) == target:
                return True
    return False


def has_active_runtimes(excluding: Optional[AppRuntime] = None) -> bool:
    """Return True if any non-shutdown runtime remains active."""
    with _runtime_lock:
        for peer in list(_ACTIVE_RUNTIMES):
            if peer is excluding or getattr(peer, "is_shutdown", False):
                continue
            return True
    return False


def get_runtime() -> Optional[AppRuntime]:
    """Return the active :class:`AppRuntime` if one has been built, else ``None``."""
    with _runtime_lock:
        return _runtime


def set_runtime(runtime: Optional[AppRuntime]) -> None:
    """Bind the active AppRuntime.  Used by bootstrap and test harnesses."""
    global _runtime
    with _runtime_lock:
        _runtime = runtime


def reset_runtime() -> None:
    """Clear the active AppRuntime.  Used in test teardown for isolation."""
    set_runtime(None)


def _current_runtime_status() -> tuple[int, bool]:
    """Return active global runtime generation and shutdown status for decoupled subscribers."""
    rt = get_runtime()
    if rt is None:
        return (0, False)
    return (int(getattr(rt, "runtime_generation", 0) or 0), bool(getattr(rt, "is_shutdown", False)))


try:
    from interaction.voice.session import register_runtime_status_resolver as _register_voice_runtime_resolver
    _register_voice_runtime_resolver(_current_runtime_status)
except Exception:
    pass


def _cleanup_partial_build(
    scheduler: Optional[DeterministicScheduler],
    agent_runner: Optional[Any] = None,
    event_bus: Optional[EventBus] = None,
    orchestrator: Optional[Orchestrator] = None,
) -> None:
    """Ensures partially constructed worker pools, runners, and subscriptions are stopped on failure."""
    if orchestrator is not None:
        try:
            orchestrator.shutdown(wait=False)
        except Exception as exc:
            logger.debug(f"[Bootstrap] Partial orchestrator cleanup notice: {exc}")
    if scheduler is not None:
        try:
            scheduler.shutdown(wait=False)
        except Exception as exc:
            logger.debug(f"[Bootstrap] Partial scheduler cleanup notice: {exc}")
    if agent_runner is not None:
        try:
            agent_runner.shutdown(wait=False, cancel_futures=True)
        except Exception as exc:
            logger.debug(f"[Bootstrap] Partial agent_runner cleanup notice: {exc}")
    if event_bus is not None:
        try:
            event_bus.unsubscribe_all()
        except Exception as exc:
            logger.debug(f"[Bootstrap] Partial event_bus cleanup notice: {exc}")


def build_runtime(
    config_dir: str = "config",
    *,
    db_path: Optional[str] = None,
    isolated: bool = False,
    max_workers: int = 4,
    model_manager: Optional[Any] = None,
    adopt_existing: bool = False,
) -> AppRuntime:
    """Construct and wire all canonical runtime components in strict dependency order.

    When ``isolated=False`` (default production mode):
      - Atomically constructs every component, rolling back on partial failure so a
        half-initialized runtime is never published.
      - Binds global singleton accessors so legacy lazy callers resolve the exact
        runtime-owned instances.
      - When ``adopt_existing=True`` (used by FastAPI lifespan), preserves any
        pre-configured live non-shutdown singletons already registered in this
        process (e.g. test harnesses that pre-seed ApprovalManager/Orchestrator).

    When ``isolated=True``:
      - Constructs a completely self-contained runtime with dedicated storage,
        approval manager, capability signer, tool registry, agents, scheduler,
        orchestrator, and pipeline without mutating global singletons or the
        global timeout resolver.
    """
    runtime_id = f"rt_{uuid.uuid4().hex[:10]}"
    scheduler: Optional[DeterministicScheduler] = None
    orchestrator: Optional[Orchestrator] = None
    agent_runner: Optional[Any] = None
    event_bus: Optional[EventBus] = EventBus()

    with _runtime_lock:
        try:
            # 1. Config
            config = ConfigManager(
                config_dir=config_dir,
                register_global_timeout_resolver=not isolated,
            )

            # 2. Events telemetry & runtime state + Persistence
            runtime_state = RuntimeState()
            telemetry = TelemetryCollector() if isolated else get_telemetry_collector()
            session_manager = SessionManager()
            context_manager = ContextManager()
            context_assembler = ContextAssembler()

            if isolated:
                task_store = TaskStateStore(db_path=db_path)
            else:
                if db_path:
                    task_store = TaskStateStore(db_path=db_path)
                    TaskStateStore.set_instance(task_store)
                else:
                    task_store = TaskStateStore.get_instance()

            # 3. Security (CapabilitySigner before ApprovalManager; bound to store.db_path)
            import os as _os
            import security.capability as _cap_mod
            import security.approval_manager as _am_mod
            import orchestration.orchestrator as _orch_mod

            existing_signer = getattr(_cap_mod, "_CANONICAL_SIGNER", None) if (adopt_existing and not isolated) else None
            if existing_signer is not None:
                capability_signer = existing_signer
            else:
                process_inst_id = f"proc_{runtime_id}"
                capability_signer = CapabilitySigner(process_instance_id=process_inst_id)

            existing_am = getattr(_am_mod, "_CANONICAL_APPROVAL_MANAGER", None) if (adopt_existing and not isolated) else None
            if (
                existing_am is not None
                and _os.path.abspath(str(getattr(existing_am, "db_path", ""))) == _os.path.abspath(str(task_store.db_path))
            ):
                approval_manager = existing_am
                capability_signer = getattr(_cap_mod, "_CANONICAL_SIGNER", None) or CapabilitySigner(
                    process_instance_id=approval_manager.process_instance_id
                )
            else:
                approval_manager = ApprovalManager(
                    db_path=str(task_store.db_path),
                    process_instance_id=capability_signer.process_instance_id,
                )

            existing_orch = getattr(_orch_mod, "_orchestrator_instance", None) if (adopt_existing and not isolated) else None
            existing_sched = getattr(existing_orch, "_scheduler", None) if existing_orch is not None else None
            can_adopt_orch = (
                existing_orch is not None
                and existing_sched is not None
                and not getattr(existing_sched, "is_shutdown", False)
            )

            # 4. Tool Registry + Calling Layer (constructed once per runtime unless adopting live test/pre-seeded wiring)
            from bootstrap.capabilities import create_default_tool_registry  # noqa: PLC0415
            from agents._concurrency import BoundedAgentCallRunner  # noqa: PLC0415
            from agents.main_agent import MainAgent, set_main_agent  # noqa: PLC0415
            from agents.planner_agent import PydanticAIPlannerAgent, set_planner_agent  # noqa: PLC0415
            from agents.execution_agent import ExecutionAgent, set_execution_agent  # noqa: PLC0415
            from agents.verifier_agent import VerifierAgent, set_verifier_agent  # noqa: PLC0415

            agent_runner = BoundedAgentCallRunner() if isolated else None

            if can_adopt_orch:
                scheduler = existing_sched
                tool_calling_layer = scheduler.tool_calling_layer
                tool_registry = tool_calling_layer.registry
                approval_manager.set_tool_defaults_resolver(build_tool_defaults_resolver(tool_registry))
                main_agent = MainAgent(task_store=task_store, call_runner=agent_runner, approval_manager=approval_manager)
                planner_agent = existing_orch.get_planner_agent() if getattr(existing_orch, "_planner_agent", None) else PydanticAIPlannerAgent(tool_registry=tool_registry, call_runner=agent_runner)
                execution_agent = getattr(scheduler, "execution_agent", None) or ExecutionAgent(registry=tool_registry, calling_layer=tool_calling_layer, call_runner=agent_runner)
                verifier_agent = getattr(scheduler, "verifier_agent", None) or VerifierAgent()
                orchestrator = existing_orch
                if getattr(orchestrator, "_approval_manager", None) is None:
                    orchestrator._approval_manager = approval_manager
            else:
                tool_registry = create_default_tool_registry(wire_global_defaults=not isolated)
                approval_manager.set_tool_defaults_resolver(build_tool_defaults_resolver(tool_registry))
                tool_calling_layer = ToolCallingLayer(
                    registry=tool_registry,
                    approval_manager=approval_manager,
                    capability_signer=capability_signer,
                    task_store=task_store,
                )

                # 5. Four Canonical General-Purpose Agents (owned explicitly by runtime)
                main_agent = MainAgent(task_store=task_store, call_runner=agent_runner, approval_manager=approval_manager)
                planner_agent = PydanticAIPlannerAgent(tool_registry=tool_registry, call_runner=agent_runner)
                execution_agent = ExecutionAgent(registry=tool_registry, calling_layer=tool_calling_layer, call_runner=agent_runner)
                verifier_agent = VerifierAgent()

                # 6. Deterministic Scheduler (receives explicit registry, calling layer, agents, store)
                scheduler = DeterministicScheduler(
                    tool_calling_layer=tool_calling_layer,
                    max_workers=max_workers,
                    execution_agent=execution_agent,
                    verifier_agent=verifier_agent,
                    task_store=task_store,
                )

                # 7. Orchestrator (receives explicit scheduler, store, agents, approval_manager)
                orchestrator = Orchestrator(
                    scheduler=scheduler,
                    task_store=task_store,
                    planner_agent=planner_agent,
                    execution_agent=execution_agent,
                    verifier_agent=verifier_agent,
                    approval_manager=approval_manager,
                )

            # 8. Input Pipeline (receives explicit orchestrator, main_agent, task_store, approval_manager)
            pipeline = UnifiedInputPipeline(
                orchestrator=orchestrator,
                main_agent=main_agent,
                task_store=task_store,
                approval_manager=approval_manager,
            )

            runtime = AppRuntime(
                runtime_id=runtime_id,
                config=config,
                task_store=task_store,
                capability_signer=capability_signer,
                approval_manager=approval_manager,
                tool_registry=tool_registry,
                tool_calling_layer=tool_calling_layer,
                main_agent=main_agent,
                planner_agent=planner_agent,
                execution_agent=execution_agent,
                verifier_agent=verifier_agent,
                scheduler=scheduler,
                orchestrator=orchestrator,
                pipeline=pipeline,
                session_manager=session_manager,
                context_manager=context_manager,
                context_assembler=context_assembler,
                runtime_state=runtime_state,
                telemetry=telemetry,
                isolated=isolated,
                agent_runner=agent_runner,
                event_bus=event_bus,
            )
            _ACTIVE_RUNTIMES.add(runtime)
            if hasattr(orchestrator, "bind_runtime_generation"):
                def _is_runtime_active(rt: AppRuntime = runtime) -> bool:
                    if rt.is_shutdown:
                        return False
                    if not rt.isolated:
                        cur = get_runtime()
                        if cur is not None and cur is not rt:
                            return False
                    return True

                orchestrator.bind_runtime_generation(
                    runtime.runtime_generation,
                    active_check=_is_runtime_active,
                )

            if not isolated:
                # Publish global compatibility bindings only after ALL components succeed
                set_event_bus(event_bus)
                set_config_manager(config)
                set_session_manager(session_manager)
                set_context_manager(context_manager)
                reset_capability_signer(capability_signer)
                reset_approval_manager(approval_manager)
                set_tool_registry(tool_registry)
                set_tool_calling_layer(tool_calling_layer)
                try:
                    from capabilities.browser.task_manager import BrowserTaskManager
                    BrowserTaskManager.get_instance().set_tool_calling_layer(tool_calling_layer)
                except Exception as _btm_err:
                    logger.warning(f"[Bootstrap] BrowserTaskManager ToolCallingLayer binding notice: {_btm_err}")
                try:
                    from capabilities.browser.drivers.browser_lifecycle import register_browser_scheduler_callbacks
                    register_browser_scheduler_callbacks(
                        confirm_fn=getattr(scheduler, "confirm_task", None),
                        reject_fn=getattr(scheduler, "reject_task", None),
                    )
                except Exception as _bl_err:
                    logger.warning(f"[Bootstrap] Browser scheduler callback wiring notice: {_bl_err}")
                set_main_agent(main_agent)
                set_planner_agent(planner_agent)
                set_execution_agent(execution_agent)
                set_verifier_agent(verifier_agent)
                set_orchestrator(orchestrator)
                set_unified_pipeline(pipeline)
                set_runtime(runtime)
                logger.info(f"[Bootstrap] Authoritative AppRuntime '{runtime_id}' built and wired.")
            else:
                logger.info(f"[Bootstrap] Isolated AppRuntime '{runtime_id}' built without global side effects.")

            return runtime

        except Exception:
            _cleanup_partial_build(
                scheduler,
                agent_runner=agent_runner,
                event_bus=event_bus,
                orchestrator=orchestrator,
            )
            raise
