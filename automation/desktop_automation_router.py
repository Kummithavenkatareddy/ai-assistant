import os
import uuid
import time
import logging
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional, List

logger = logging.getLogger(__name__)

# Try importing Win32 libraries for Windows context info
try:
    import win32gui
    import win32process
    import win32api
    import win32con
    HAS_WIN32 = True
except ImportError:
    HAS_WIN32 = False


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
        action_id: Optional[str] = None
    ):
        self.action_id = action_id or f"act_{uuid.uuid4().hex[:8]}"
        self.action_type = action_type.strip().lower()
        self.target = target
        self.application = application.strip().lower()
        self.text = text
        self.expected_result = expected_result
        self.timeout = timeout
        self.metadata = metadata or {}


from core.models import ActionResult


class AutomationContext:
    """Shared context assembled once per automation request."""
    def __init__(self):
        self.hwnd = 0
        self.window_title = ""
        self.process_name = ""
        self.active_executable = ""
        self.cursor_position = (0, 0)
        self.monitor_info = {}

        if HAS_WIN32:
            try:
                self.hwnd = win32gui.GetForegroundWindow()
                if self.hwnd:
                    self.window_title = win32gui.GetWindowText(self.hwnd)
                    try:
                        _, pid = win32process.GetWindowThreadProcessId(self.hwnd)
                        if pid:
                            handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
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


class AutomationCapability(ABC):
    """Abstract interface defining an automation strategy."""
    
    @property
    @abstractmethod
    def priority(self) -> int:
        """Priority weight (higher values run first)."""
        pass

    @abstractmethod
    def supports(self, action: AutomationAction, context: AutomationContext) -> bool:
        """Determines if this capability can process the given action."""
        pass

    @abstractmethod
    def confidence(self, action: AutomationAction, context: AutomationContext) -> float:
        """Confidence score (0.0 to 1.0) indicating suitability for this action."""
        pass

    @abstractmethod
    def execute(self, action: AutomationAction, context: AutomationContext) -> ActionResult:
        """Executes the action and returns a structured result."""
        pass

    @abstractmethod
    def get_health(self) -> str:
        """Returns health status: 'AVAILABLE', 'DISABLED', 'TEMPORARILY_UNAVAILABLE', 'UNSUPPORTED'."""
        pass


class AutomationRegistry:
    """Manages dynamic registration and discovery of capabilities."""
    _capabilities: List[AutomationCapability] = []

    @classmethod
    def register(cls, capability: AutomationCapability):
        # Prevent double registration
        for c in cls._capabilities:
            if c.__class__ == capability.__class__:
                return
        cls._capabilities.append(capability)
        logger.info(f"[AutomationRegistry] Registered: {capability.__class__.__name__} | Priority: {capability.priority}")

    @classmethod
    def get_all_capabilities(cls) -> List[AutomationCapability]:
        return cls._capabilities

    @classmethod
    def reset(cls):
        """Clears registry (useful for clean unit test suites)."""
        cls._capabilities.clear()

    @classmethod
    def discover_capabilities(cls):
        """Dynamically discover capabilities inside the automation package."""
        try:
            import automation.native_capabilities
        except ImportError as e:
            logger.debug(f"[Registry] Dynamic import of native_capabilities omitted: {e}")
        try:
            import automation.uia_capability
        except ImportError as e:
            logger.debug(f"[Registry] Dynamic import of uia_capability omitted: {e}")
        try:
            import automation.whatsapp_capability
        except ImportError as e:
            logger.debug(f"[Registry] Dynamic import of whatsapp_capability omitted: {e}")
        try:
            import automation.vision_capability
        except ImportError as e:
            logger.debug(f"[Registry] Dynamic import of vision_capability omitted: {e}")


class DesktopAutomationRouter:
    """Handles capability matching, filtering, and ordering logic."""
    def select_capabilities(self, action: AutomationAction, context: AutomationContext) -> List[AutomationCapability]:
        candidates = []
        for cap in AutomationRegistry.get_all_capabilities():
            if cap.get_health() in ("DISABLED", "UNSUPPORTED"):
                continue
            try:
                if cap.supports(action, context):
                    candidates.append(cap)
            except Exception as e:
                logger.warning(f"[Router] Capability {cap.__class__.__name__}.supports check failed: {e}")
        
        # Order by priority (descending), then by confidence (descending)
        candidates.sort(key=lambda c: (-c.priority, -c.confidence(action, context)))

        cand_log_lines = []
        for idx, cap in enumerate(candidates, 1):
            conf = cap.confidence(action, context)
            cand_log_lines.append(f"{idx}. {cap.__class__.__name__} | priority={cap.priority} | confidence={conf:.1f}")
        
        logger.info(f"[DesktopAutomationRouter] Action={action.action_type}\nCandidate capabilities:\n" + "\n".join(cand_log_lines))
        if candidates:
            logger.info(f"[DesktopAutomationRouter] Selected: {candidates[0].__class__.__name__}")
        return candidates


class ExecutionCoordinator:
    """Orchestrates system automation runs, result verification, and fallbacks."""
    def __init__(self):
        # Discover all built-in capabilities on initialization
        AutomationRegistry.discover_capabilities()
        self.router = DesktopAutomationRouter()

    def execute_action(self, action: AutomationAction) -> ActionResult:
        start_time = time.time()
        context = AutomationContext()
        
        logger.info(
            f"[Coordinator][{action.action_id}] Executing action={action.action_type!r} "
            f"target={action.target!r} foreground_app={context.process_name!r}"
        )
        
        candidates = self.router.select_capabilities(action, context)
        if not candidates:
            duration = round(time.time() - start_time, 3)
            logger.warning(f"[Coordinator][{action.action_id}] No supported capabilities found.")
            return ActionResult("NOT_SUPPORTED", duration, failure_reason="No capable strategies found for action.")

        candidate_names = [c.__class__.__name__ for c in candidates]
        logger.info(f"[Coordinator][{action.action_id}] Eligible capabilities: {candidate_names}")

        last_failure_res = None
        for cap in candidates:
            cap_name = cap.__class__.__name__
            logger.info(f"[Coordinator][{action.action_id}] Executing strategy: {cap_name}")
            cap_start = time.time()
            try:
                res = cap.execute(action, context)
                cap_duration = round(time.time() - cap_start, 3)
                
                if res.status == "SUCCESS":
                    logger.info(
                        f"[Coordinator][{action.action_id}] Action execution SUCCESS via {cap_name} in {cap_duration}s. "
                        f"Verification: {res.verification_status}"
                    )
                    # Propagate execution time
                    res.execution_time = round(time.time() - start_time, 3)
                    return res
                else:
                    last_failure_res = res
                    logger.warning(
                        f"[Coordinator][{action.action_id}] Strategy {cap_name} failed: {res.failure_reason}. "
                        f"Falling back..."
                    )
                    # Fail fast for unrecoverable errors that must never fallback or replan
                    err = res.error_type or res.metadata.get("status") or res.metadata.get("error")
                    if err in ("UNKNOWN_CONTACT", "AMBIGUOUS_CONTACT", "AMBIGUOUS_ACTION_ARGUMENTS"):
                        res.execution_time = round(time.time() - start_time, 3)
                        return res
            except Exception as e:
                cap_duration = round(time.time() - cap_start, 3)
                logger.error(
                    f"[Coordinator][{action.action_id}] Strategy {cap_name} crashed: {e}", 
                    exc_info=True
                )
                
        duration = round(time.time() - start_time, 3)
        logger.error(f"[Coordinator][{action.action_id}] All candidate strategies failed.")
        if last_failure_res is not None:
            last_failure_res.execution_time = duration
            return last_failure_res
        return ActionResult("FAILED", duration, failure_reason="All capability strategies failed or verification failed.")
