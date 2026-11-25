"""
Canonical Production Adapter for Sam V2 Multi-Agent Architecture.

Acts as the thin, safe production bridge between external interaction entry points
and the internal V2 orchestration runtime.

Governing Contracts & Invariants:
1. Thin adapter: NEVER becomes an orchestration engine; NEVER contains planning logic.
2. Scheduler is the sole task lifecycle authority: Adapter NEVER executes tools or schedules tasks directly.
3. Sole execution boundary: All tool executions pass strictly through ToolCallingLayer -> ToolRegistry.
4. Sole model boundary: All LLM inference passes strictly through ModelResourceManager.
5. Zero OS bypass: Adapter never calls OS APIs, never invokes subprocess, pyautogui, or Win32 directly.
6. Session continuity: Preserves conversation history and context across user turns.
7. Safe Shadow Mode: In shadow mode, intercepts and suppresses any side-effecting actions.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Optional, Dict, Any, List

from core.runtime_mode import RuntimeMode, get_runtime_mode
from core.integration.runtime import (
    V2IntegrationRuntime,
    IntegrationTurnResult,
    create_default_integration_model_manager,
)
from core.session.context import SessionContext
from core.system_events.event_types import SystemEventType
from execution.tools.registry import ToolRegistry
from execution.tools.calling_layer import ToolCallingLayer
from execution.tools.builtins import create_default_tool_registry
from models.resource_manager.interfaces import IModelResourceManager
from models.resource_manager.requests import ModelRole

logger = logging.getLogger("SAM.V2.ProductionAdapter")


class V2ProductionAdapter:
    """
    Production adapter providing a clean, thread-safe, thin API surface around
    the V2 Multi-Agent Runtime.
    """

    def __init__(
        self,
        runtime: Optional[V2IntegrationRuntime] = None,
        tool_registry: Optional[ToolRegistry] = None,
        model_manager: Optional[IModelResourceManager] = None,
        is_shadow: bool = False,
        max_workers: int = 4,
    ) -> None:
        self._lock = threading.RLock()
        self._is_shadow_default = is_shadow

        if runtime is not None:
            self.runtime = runtime
        elif is_shadow:
            # Compose canonical real V2 components
            reg = tool_registry or create_default_tool_registry()
            tcl = ToolCallingLayer(registry=reg, is_shadow_mode=is_shadow)
            mm = model_manager or create_default_integration_model_manager()
            self.runtime = V2IntegrationRuntime(
                tool_registry=reg,
                tool_calling_layer=tcl,
                model_manager=mm,
                max_workers=max_workers,
            )
        else:
            self.runtime = None

        logger.info(
            f"[V2ProductionAdapter] Initialized. mode={get_runtime_mode().value} "
            f"shadow_default={self._is_shadow_default} canonical_admission={self.runtime is None}"
        )

    def submit_text(
        self,
        text: str,
        session_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        is_shadow: Optional[bool] = None,
        wait_for_completion: bool = True,
        timeout: Optional[float] = None,
    ) -> IntegrationTurnResult:
        """
        Accepts one user text turn and executes it through the canonical V2 pipeline.
        
        Args:
            text: Raw user utterance or command.
            session_id: Optional existing session ID; creates or reuses persistent SessionContext.
            metadata: Optional correlation or request metadata.
            is_shadow: Explicit shadow mode override (dry-run without side effects).
            wait_for_completion: Whether to block until turn is complete.
            timeout: Maximum wait time in seconds.

        Returns:
            IntegrationTurnResult with full task outcomes, telemetry, and response text.
        """
        clean_text = text.strip() if text else ""
        if not (is_shadow if is_shadow is not None else self._is_shadow_default):
            from core.unified_input_pipeline import get_unified_pipeline
            meta = dict(metadata or {})
            meta["session_id"] = session_id or meta.get("session_id", "default_session")
            request_id = get_unified_pipeline().submit("TEXT", clean_text, meta)
            return IntegrationTurnResult(session_id=meta["session_id"], turn_id=request_id,
                                         status="SUBMITTED", response_text="Request submitted")
        if not clean_text:
            sid = session_id or self.runtime.session_manager.active_session_id
            return IntegrationTurnResult(
                session_id=sid,
                turn_id="turn_empty",
                status="EMPTY_INPUT",
                response_text="No command received.",
            )

        active_mode = get_runtime_mode()
        effective_shadow = (
            is_shadow if is_shadow is not None
            else (self._is_shadow_default or active_mode == RuntimeMode.SHADOW)
        )

        # Configure shadow mode on the calling layer for this invocation
        self.runtime.tool_calling_layer.is_shadow_mode = effective_shadow

        logger.info(
            f"[V2_PRODUCTION_ADAPTER][TURN_START]\n"
            f"runtime_mode={active_mode.value}\n"
            f"is_shadow={effective_shadow}\n"
            f"session_id={session_id or 'auto'}\n"
            f"input=\"{clean_text}\""
        )

        t_start = time.time()
        result = self.runtime.submit_user_input(
            user_input=clean_text,
            session_id=session_id,
            wait_for_completion=wait_for_completion,
            timeout=timeout,
        )
        dur_ms = (time.time() - t_start) * 1000.0

        logger.info(
            f"[V2_PRODUCTION_ADAPTER][TURN_COMPLETE]\n"
            f"runtime_mode={active_mode.value}\n"
            f"session_id={result.session_id}\n"
            f"turn_id={result.turn_id}\n"
            f"graph_id={result.graph_id or 'none'}\n"
            f"status={result.status}\n"
            f"task_count={len(result.task_results)}\n"
            f"duration_ms={dur_ms:.2f}\n"
            f"response=\"{result.response_text[:80]}\""
        )

        return result

    def confirm(
        self,
        approved: bool,
        confirmation_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> IntegrationTurnResult:
        """Submits an explicit user confirmation decision (yes/no) to pending actions."""
        return self.runtime.confirm(
            approved=approved,
            confirmation_id=confirmation_id,
            session_id=session_id,
        )

    def cancel_turn(
        self,
        target: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> bool:
        """
        Cooperatively cancels an ongoing turn, active graph, or individual task.
        """
        from core.orchestrator import get_orchestrator
        if self.runtime is None:
            return bool(target and get_orchestrator().cancel_task(target))
        if target and target.startswith("graph_"):
            return self.runtime.cancel_graph(target, session_id=session_id)
        elif target and target.startswith("task_"):
            return self.runtime.cancel_task(target)
        else:
            sid = session_id or self.runtime.session_manager.active_session_id
            session = self.runtime.session_manager.get_session(sid)
            active_gid = session.active_graph_ids[-1] if (session and session.active_graph_ids) else None
            if active_gid:
                return self.runtime.cancel_graph(active_gid, session_id=sid)
            return False

    def get_status(self) -> Dict[str, Any]:
        """Returns structured diagnostic status of the V2 production adapter."""
        if self.runtime is None:
            return {"runtime_mode": get_runtime_mode().value, "canonical_admission": True}
        with self._lock:
            active_sid = self.runtime.session_manager.active_session_id
            session = self.runtime.session_manager.get_session(active_sid) if active_sid else None
            return {
                "runtime_mode": get_runtime_mode().value,
                "is_shadow_default": self._is_shadow_default,
                "active_session_id": active_sid,
                "turn_count": len(session.turns) if session else 0,
                "active_graph_id": session.active_graph_ids[-1] if (session and session.active_graph_ids) else None,
                "pending_confirmations": len(session.pending_confirmations) if session else 0,
                "tools_count": len(self.runtime.tool_registry.list_tools()),
                "events_buffered": len(self.runtime.events),
            }

    def shutdown(self) -> None:
        """Cleanly releases scheduler resources and worker threads."""
        if self.runtime is not None:
            self.runtime.shutdown()


# Global Singleton Container
_global_v2_adapter: Optional[V2ProductionAdapter] = None
_adapter_lock = threading.Lock()


def get_v2_production_adapter(
    runtime: Optional[V2IntegrationRuntime] = None,
    force_new: bool = False,
) -> V2ProductionAdapter:
    """Returns the singleton V2ProductionAdapter instance."""
    global _global_v2_adapter
    with _adapter_lock:
        if _global_v2_adapter is None or force_new:
            _global_v2_adapter = V2ProductionAdapter(runtime=runtime)
        return _global_v2_adapter


def reset_v2_production_adapter() -> None:
    """Cleans up the active V2ProductionAdapter singleton (for test isolation)."""
    global _global_v2_adapter
    with _adapter_lock:
        if _global_v2_adapter is not None:
            try:
                _global_v2_adapter.shutdown()
            except Exception:
                pass
            _global_v2_adapter = None
