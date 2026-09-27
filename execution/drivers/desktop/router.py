"""
Canonical Desktop Automation Router for Sam V2.
Physically migrated into execution/drivers/desktop/router.py during Phase E6.

Responsibility:
- Capability registration and discovery
- Strategy selection (priority + confidence scoring)
- Fallback chain orchestration
- Execution coordination

MUST NOT:
- Own tasks or task lifecycle
- Invoke Orchestrator, TaskScheduler, or LLM
- Make global scheduling decisions
- Create resource locks (TaskScheduler owns those)
"""

from __future__ import annotations

import os
import time
import uuid
import logging
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional, List

from contracts.action_result import ActionResult

logger = logging.getLogger(__name__)

# Win32 optional import
try:
    import win32gui
    import win32process
    import win32api
    import win32con
    HAS_WIN32 = True
except ImportError:
    HAS_WIN32 = False


# ---------------------------------------------------------------------------
# Action payload
# ---------------------------------------------------------------------------

class AutomationAction:
    """Extensible action payload representing a desktop automation command."""

    def __init__(
        self,
        action_type: str,
        target: str = "",
        application: str = "",
        text: str = "",
        expected_result: str = "",
        timeout: float = 10.0,
        metadata: Optional[Dict[str, Any]] = None,
        action_id: Optional[str] = None,
    ):
        self.action_id = action_id or f"act_{uuid.uuid4().hex[:8]}"
        self.action_type = action_type.strip().lower()
        self.target = target
        self.application = application.strip().lower()
        self.text = text
        self.expected_result = expected_result
        self.timeout = timeout
        self.metadata = metadata or {}


# ---------------------------------------------------------------------------
# Context (Win32 snapshot)
# ---------------------------------------------------------------------------

class AutomationContext:
    """Shared context assembled once per automation request via Win32."""

    def __init__(self) -> None:
        self.hwnd = 0
        self.window_title = ""
        self.process_name = ""
        self.active_executable = ""
        self.cursor_position = (0, 0)
        self.monitor_info: Dict[str, Any] = {}

        if HAS_WIN32:
            try:
                self.hwnd = win32gui.GetForegroundWindow()
                if self.hwnd:
                    self.window_title = win32gui.GetWindowText(self.hwnd)
                    try:
                        _, pid = win32process.GetWindowThreadProcessId(self.hwnd)
                        if pid:
                            handle = win32api.OpenProcess(
                                win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid
                            )
                            try:
                                self.active_executable = win32process.GetModuleFileNameEx(handle, 0)
                                self.process_name = os.path.basename(self.active_executable)
                            finally:
                                win32api.CloseHandle(handle)
                    except Exception:
                        pass
            except Exception:
                pass
            try:
                self.cursor_position = win32api.GetCursorPos()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Capability interface
# ---------------------------------------------------------------------------

class AutomationCapability(ABC):
    """Abstract interface defining a desktop automation strategy."""

    @property
    @abstractmethod
    def priority(self) -> int:
        """Priority weight (higher runs first)."""

    @abstractmethod
    def supports(self, action: AutomationAction, context: AutomationContext) -> bool:
        """Returns True if this capability can handle the action."""

    @abstractmethod
    def confidence(self, action: AutomationAction, context: AutomationContext) -> float:
        """Confidence score 0.0–1.0 for this action."""

    @abstractmethod
    def execute(self, action: AutomationAction, context: AutomationContext) -> ActionResult:
        """Execute the action and return a canonical ActionResult."""

    @abstractmethod
    def get_health(self) -> str:
        """Returns 'AVAILABLE', 'DISABLED', 'TEMPORARILY_UNAVAILABLE', or 'UNSUPPORTED'."""


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

class AutomationRegistry:
    """Manages dynamic registration and discovery of capabilities."""

    _capabilities: List[AutomationCapability] = []

    @classmethod
    def register(cls, capability: AutomationCapability) -> None:
        for c in cls._capabilities:
            if c.__class__ == capability.__class__:
                return
        cls._capabilities.append(capability)
        logger.info(
            f"[AutomationRegistry] Registered: {capability.__class__.__name__} | Priority: {capability.priority}"
        )

    @classmethod
    def get_all_capabilities(cls) -> List[AutomationCapability]:
        return cls._capabilities

    @classmethod
    def reset(cls) -> None:
        """Clears the registry (useful for clean unit-test suites)."""
        cls._capabilities.clear()

    @classmethod
    def discover_capabilities(cls) -> None:
        """Dynamically discover capabilities from the canonical execution drivers package."""
        # Native capabilities (window, app-launch, keyboard media keys, explorer, vscode, chrome)
        try:
            import execution.drivers.desktop.native  # noqa: F401
        except ImportError as e:
            logger.debug(f"[Registry] native capabilities import omitted: {e}")
        # UI Automation
        try:
            import execution.drivers.desktop.uia  # noqa: F401
        except ImportError as e:
            logger.debug(f"[Registry] uia capabilities import omitted: {e}")
        # Vision fallback
        try:
            import execution.drivers.desktop.vision  # noqa: F401
        except ImportError as e:
            logger.debug(f"[Registry] vision capability import omitted: {e}")
        # WhatsApp (desktop automation path, still supported)
        try:
            import execution.drivers.desktop.whatsapp  # noqa: F401
        except ImportError as e:
            logger.debug(f"[Registry] whatsapp capability import omitted: {e}")


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------

class DesktopAutomationRouter:
    """Handles capability matching, confidence scoring, and ordering.

    Responsibility: execution-level strategy selection ONLY.
    Must NOT invoke Orchestrator, TaskScheduler, or LLM.
    """

    def select_capabilities(
        self, action: AutomationAction, context: AutomationContext
    ) -> List[AutomationCapability]:
        candidates = []
        for cap in AutomationRegistry.get_all_capabilities():
            if cap.get_health() in ("DISABLED", "UNSUPPORTED"):
                continue
            try:
                if cap.supports(action, context):
                    candidates.append(cap)
            except Exception as e:
                logger.warning(
                    f"[Router] Capability {cap.__class__.__name__}.supports check failed: {e}"
                )

        # Sort: higher priority first, then higher confidence
        candidates.sort(key=lambda c: (-c.priority, -c.confidence(action, context)))

        lines = [
            f"  {i}. {c.__class__.__name__} | priority={c.priority} | confidence={c.confidence(action, context):.1f}"
            for i, c in enumerate(candidates, 1)
        ]
        logger.info(
            f"[DesktopAutomationRouter] Action={action.action_type} "
            f"candidates=\n" + "\n".join(lines)
        )
        if candidates:
            logger.info(f"[DesktopAutomationRouter] Selected: {candidates[0].__class__.__name__}")
        return candidates


# ---------------------------------------------------------------------------
# ExecutionCoordinator — pure execution, no scheduling, no LLM
# ---------------------------------------------------------------------------

class ExecutionCoordinator:
    """Runs automation attempts in capability-priority order with fallback.

    IMPORTANT ARCHITECTURAL BOUNDARY:
    - Does NOT own tasks
    - Does NOT call Orchestrator or TaskScheduler
    - Does NOT call LLM
    - Does NOT create resource locks
    TaskScheduler remains the sole owner of authoritative resource locks.
    """

    def __init__(self) -> None:
        AutomationRegistry.discover_capabilities()
        self.router = DesktopAutomationRouter()

    def execute_action(self, action: AutomationAction) -> ActionResult:
        start_time = time.time()
        context = AutomationContext()

        logger.info(
            f"[Coordinator][{action.action_id}] action={action.action_type!r} "
            f"target={action.target!r} fg_app={context.process_name!r}"
        )

        candidates = self.router.select_capabilities(action, context)
        if not candidates:
            duration = round(time.time() - start_time, 3)
            logger.warning(f"[Coordinator][{action.action_id}] No supported capabilities found.")
            return ActionResult.execution_failure(
                action=action.action_type,
                error="No capable strategies found for action.",
                error_type="NoCapabilityError",
            )

        last_failure: Optional[ActionResult] = None
        for cap in candidates:
            cap_name = cap.__class__.__name__
            cap_start = time.time()
            try:
                res = cap.execute(action, context)
                cap_dur = round(time.time() - cap_start, 3)

                # Canonical ActionResult uses .success
                if res.success:
                    logger.info(
                        f"[Coordinator][{action.action_id}] SUCCESS via {cap_name} in {cap_dur}s. "
                        f"verification={res.verification_status}"
                    )
                    return res

                last_failure = res
                logger.warning(
                    f"[Coordinator][{action.action_id}] {cap_name} failed: {res.failure_reason}. Falling back..."
                )

                # Fast-fail for unrecoverable errors
                err_type = res.error_type or ""
                if err_type in ("UNKNOWN_CONTACT", "AMBIGUOUS_CONTACT", "AMBIGUOUS_ACTION_ARGUMENTS"):
                    return res

            except Exception as exc:
                cap_dur = round(time.time() - cap_start, 3)
                logger.error(
                    f"[Coordinator][{action.action_id}] {cap_name} crashed in {cap_dur}s: {exc}",
                    exc_info=True,
                )
                last_failure = ActionResult.execution_failure(
                    action=action.action_type,
                    error=str(exc),
                    error_type=type(exc).__name__,
                )

        logger.error(f"[Coordinator][{action.action_id}] All candidate strategies failed.")
        if last_failure is not None:
            return last_failure
        return ActionResult.execution_failure(
            action=action.action_type,
            error="All capability strategies failed.",
            error_type="AllStrategiesFailedError",
        )


__all__ = [
    "AutomationAction",
    "AutomationContext",
    "AutomationCapability",
    "AutomationRegistry",
    "DesktopAutomationRouter",
    "ExecutionCoordinator",
]
