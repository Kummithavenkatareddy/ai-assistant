"""
Ordered startup and shutdown lifecycle for Sam V2 AppRuntime.

Startup invariants:
- Thread-safe and re-entrant-guarded against concurrent or duplicate startup.
- Never reuses a permanently stopped scheduler on restart after completed shutdown.
- Cleans up and does not publish partial runtime state if trusted crash recovery fails.
- Shutdown stops scheduler cleanly and preserves OUTCOME_UNKNOWN task state.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Optional

from logs.logger import logger
from bootstrap.composition import (
    AppRuntime,
    build_runtime,
    get_runtime,
    has_active_runtimes,
    has_other_active_runtime_for_db,
    reset_runtime,
)

_lifecycle_lock = threading.RLock()


async def startup(
    config_dir: str = "config",
    *,
    force_rebuild: bool = False,
    db_path: Optional[str] = None,
    adopt_existing: bool = False,
) -> AppRuntime:
    """Full ordered startup with duplicate-start protection and fail-closed recovery."""
    with _lifecycle_lock:
        existing = get_runtime()
        if existing is not None and not existing.is_shutdown and not existing.scheduler.is_shutdown and not force_rebuild:
            if existing.is_started:
                logger.info(f"[Bootstrap] Reusing already-started active AppRuntime '{existing.runtime_id}'.")
                return existing
        elif existing is not None and (existing.is_shutdown or existing.scheduler.is_shutdown):
            # Permanently stopped scheduler must never be reused on restart
            reset_runtime()

        runtime = build_runtime(config_dir=config_dir, db_path=db_path, adopt_existing=adopt_existing)

    # Security crash recovery sweep — MUST precede durable queue recovery.
    try:
        sweep_stats = runtime.approval_manager.startup_crash_recovery_sweep()
        logger.info(f"[Bootstrap] Security sweep completed: {sweep_stats}")
    except Exception as exc:
        logger.error("[Bootstrap] Trusted recovery sweep failed; startup refused and runtime rolled back.")
        shutdown(runtime)
        if not runtime.isolated and get_runtime() is runtime:
            reset_runtime()
        raise RuntimeError("Trusted recovery failed") from exc

    # Durable queue recovery (blocking DB I/O; offloaded to thread pool).
    try:
        await asyncio.to_thread(runtime.orchestrator.recover_durable_queue)
    except Exception as exc:
        logger.error(f"[Bootstrap] Durable queue recovery failed: {exc}")
        shutdown(runtime)
        if not runtime.isolated and get_runtime() is runtime:
            reset_runtime()
        raise

    try:
        from memory.episodic_memory import allow_episodic_background  # noqa: PLC0415
        allow_episodic_background()
    except Exception:
        pass

    if not runtime.isolated and getattr(runtime, "input_arbiter", None) is not None:
        try:
            from config.settings import get_safety_config  # noqa: PLC0415
            if bool(get_safety_config().get("enable_input_arbitration", False)):
                runtime.input_arbiter.start()
        except Exception as exc:
            logger.warning(f"[Bootstrap] InputArbiter startup notice: {exc}")

    runtime.mark_started()
    logger.info(f"[Bootstrap] Durable queue recovery complete; runtime '{runtime.runtime_id}' ready.")
    return runtime


def shutdown(runtime: Optional[AppRuntime] = None) -> None:
    """Ordered, non-blocking shutdown.

    Stops the scheduler (which preserves ``OUTCOME_UNKNOWN`` state and cancels
    cancellable in-flight tokens), marks runtime as shut down so it will never
    be reused, and clears the active global binding if shutting down the active runtime.
    """
    with _lifecycle_lock:
        rt = runtime or get_runtime()
        if rt is None:
            logger.debug("[Bootstrap] shutdown() called with no active AppRuntime; nothing to do.")
            return

        if rt.is_shutdown:
            logger.debug(f"[Bootstrap] AppRuntime '{rt.runtime_id}' already shut down.")
            return

        if getattr(rt, "input_arbiter", None) is not None:
            try:
                rt.input_arbiter.stop()
            except Exception as exc:
                logger.debug(f"[Bootstrap] Runtime input_arbiter shutdown notice: {exc}")

        if getattr(rt, "safety_controller", None) is not None:
            try:
                rt.safety_controller.shutdown()
            except Exception as exc:
                logger.debug(f"[Bootstrap] Runtime safety_controller shutdown notice: {exc}")

        if getattr(rt, "orchestrator", None) is not None:
            try:
                rt.orchestrator.shutdown(wait=False)
            except Exception as exc:
                logger.debug(f"[Bootstrap] Orchestrator shutdown notice: {exc}")

        try:
            rt.scheduler.shutdown(wait=False)
            logger.info(f"[Bootstrap] Scheduler shut down for runtime '{rt.runtime_id}'.")
        except Exception as exc:
            logger.warning(f"[Bootstrap] Scheduler shutdown warning (non-fatal): {exc}")

        if getattr(rt, "agent_runner", None) is not None:
            try:
                rt.agent_runner.shutdown(wait=False, cancel_futures=True)
            except Exception as exc:
                logger.debug(f"[Bootstrap] Runtime agent_runner shutdown notice: {exc}")

        if not has_active_runtimes(excluding=rt):
            try:
                from memory.episodic_memory import shutdown_episodic_background  # noqa: PLC0415
                shutdown_episodic_background(timeout_sec=2.5)
            except Exception as exc:
                logger.debug(f"[Bootstrap] Episodic background shutdown notice: {exc}")

        if rt.isolated and getattr(rt, "task_store", None) is not None:
            try:
                db_key = str(rt.task_store.db_path)
                if not has_other_active_runtime_for_db(rt, db_key):
                    from persistence.database import close_connections_for_path  # noqa: PLC0415
                    from memory import reset_memory_singletons  # noqa: PLC0415
                    close_connections_for_path(db_key)
                    reset_memory_singletons(target_db_path=db_key)
            except Exception as exc:
                logger.debug(f"[Bootstrap] Database connection close notice: {exc}")

        if not rt.isolated and (get_runtime() is rt or get_runtime() is None):
            try:
                from agents._concurrency import reset_agent_call_runner  # noqa: PLC0415
                reset_agent_call_runner(wait=False)
            except Exception as exc:
                logger.debug(f"[Bootstrap] Agent call runner shutdown notice: {exc}")
            try:
                from execution.tools.calling_layer import reset_tool_calling_layer  # noqa: PLC0415
                from execution.visualization.controller import get_visualization_controller  # noqa: PLC0415
                from capabilities.browser.task_manager import BrowserTaskManager  # noqa: PLC0415
                reset_tool_calling_layer()
                try:
                    get_visualization_controller().shutdown()
                except Exception:
                    pass
                if BrowserTaskManager._instance is not None:
                    BrowserTaskManager._instance.set_tool_calling_layer(None)
            except Exception as exc:
                logger.debug(f"[Bootstrap] ToolCallingLayer shutdown reset notice: {exc}")

        if getattr(rt, "perception_service", None) is not None:
            if not rt.isolated:
                try:
                    from core.desktop_context_manager import get_desktop_context_manager  # noqa: PLC0415
                    get_desktop_context_manager().unsubscribe(rt.perception_service.on_desktop_context_update)
                except Exception:
                    pass
            try:
                rt.perception_service.shutdown()
            except Exception as exc:
                logger.debug(f"[Bootstrap] Runtime perception_service shutdown notice: {exc}")

        if getattr(rt, "event_bus", None) is not None:
            try:
                rt.event_bus.unsubscribe_all()
            except Exception as exc:
                logger.debug(f"[Bootstrap] Runtime event_bus cleanup notice: {exc}")

        rt.mark_shutdown()
        if not rt.isolated and get_runtime() is rt:
            reset_runtime()
            from events.bus import reset_event_bus  # noqa: PLC0415
            from events.state import reset_runtime_state  # noqa: PLC0415
            from events.telemetry import reset_telemetry_collector  # noqa: PLC0415
            from orchestration.orchestrator import reset_orchestrator  # noqa: PLC0415
            from interaction.input_pipeline import reset_unified_pipeline  # noqa: PLC0415
            from interaction.sessions.manager import reset_session_manager  # noqa: PLC0415
            from interaction.context.manager import reset_context_manager  # noqa: PLC0415
            from interaction.conversation.manager import reset_conversation_manager  # noqa: PLC0415
            from interaction.pending.pending_interaction import reset_pending_interaction_manager  # noqa: PLC0415
            from interaction.pending.confirmation_manager import reset_confirmation_manager  # noqa: PLC0415
            from interaction.routing.layer1_router import reset_layer1_intent_router  # noqa: PLC0415
            from interaction.routing.laya_classifier import reset_laya_classifier  # noqa: PLC0415
            from interaction.routing.pending_resolver import reset_pending_interaction_resolver  # noqa: PLC0415
            from interaction.voice import reset_voice_singletons  # noqa: PLC0415
            from memory import reset_memory_singletons  # noqa: PLC0415
            from perception.service import reset_perception_service  # noqa: PLC0415
            from security.safety_controller import reset_safety_controller  # noqa: PLC0415

            reset_perception_service()
            reset_safety_controller()
            reset_voice_singletons()
            reset_unified_pipeline()
            reset_pending_interaction_resolver()
            reset_layer1_intent_router()
            reset_laya_classifier()
            reset_pending_interaction_manager()
            reset_confirmation_manager(None)
            reset_conversation_manager()
            reset_context_manager()
            reset_session_manager()
            reset_memory_singletons()
            if not has_active_runtimes(excluding=rt):
                try:
                    from providers.llm.factory import close_provider_sessions  # noqa: PLC0415
                    close_provider_sessions()
                except Exception:
                    pass
                try:
                    from capabilities.browser.drivers.browser_lifecycle import get_browser_lifecycle_manager  # noqa: PLC0415
                    get_browser_lifecycle_manager().shutdown_all_managed()
                except Exception:
                    pass
            reset_runtime_state()
            reset_telemetry_collector()
            reset_event_bus(clear_subscriptions=True)
            reset_orchestrator()
