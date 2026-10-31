"""
Sam Harness - Central Orchestrator for Sam / Buddy.

Phase 1: Introduces deterministic handling for `open_app` commands with zero LLM calls.
Implements the 6-stage lifecycle:
Context -> Intent -> Plan -> Execute -> Verify -> Respond
"""

import time
import re
from typing import Optional, Dict, Any, List, Tuple

from logs.logger import logger
from core.fast_router import fast_classify_intent, normalize_addressing
from core.task_scheduler import Task, get_task_scheduler

APP_DISPLAY_NAMES = {
    "spotify": "Spotify",
    "chrome": "Chrome",
    "vscode": "VS Code",
    "notepad": "Notepad",
    "calculator": "Calculator",
    "whatsapp": "WhatsApp",
    "file_explorer": "File Explorer",
    "word": "Word",
    "excel": "Excel",
    "powerpoint": "PowerPoint",
    "paint": "Paint",
}


def format_app_display_name(raw_name: str) -> str:
    """Format an internal app key into a user-facing display name."""
    norm = (raw_name or "").lower().strip()
    if norm in APP_DISPLAY_NAMES:
        return APP_DISPLAY_NAMES[norm]
    # Fallback: title case
    return raw_name.replace("_", " ").title() if raw_name else "App"


def is_valid_contact_name(text: str) -> bool:
    """
    Validates whether an input string is a plausible person or entity contact name.
    Rejects strings containing command verbs, conversational phrases, or non-name structures.
    """
    if not text:
        return False
    clean = text.strip().strip("\"'").rstrip(".!?")
    if not clean:
        return False
    words = clean.split()
    # Contact names are typically 1 to 4 words (e.g., "Rahul", "Suhas Naik", "Mom", "Dr. John")
    if len(words) > 4:
        return False
    action_verbs = {
        "open", "launch", "start", "play", "search", "close", "browse", "run",
        "switch", "calculate", "show", "create", "delete", "give", "make", "find",
        "set", "get", "turn", "read", "write", "check", "listen", "volume", "mute",
        "lock", "shut", "quit", "exit", "help", "what", "where", "how", "why", "when"
    }
    lower_words = [w.lower().rstrip(".,!?") for w in words]
    if any(w in action_verbs for w in lower_words):
        return False
    lower_full = clean.lower()
    from core.confirmation_manager import CONFIRMATION_TOKENS
    if lower_full in CONFIRMATION_TOKENS or any(w in CONFIRMATION_TOKENS for w in lower_words):
        return False
    conversational_phrases = {
        "i don't know", "never mind", "good one", "round out", "what's up",
        "how are you", "nothing", "nothing much", "yes please", "no thanks",
        "new request", "new task", "different request", "start over",
        "start a new request", "forget it", "nevermind", "abandon"
    }
    if lower_full in conversational_phrases or any(lower_full.startswith(p) for p in ("new request", "start over", "never mind")):
        return False
    # Only allow characters valid in person names
    if not re.match(r"^[A-Za-z0-9\.\'\-\s]+$", clean):
        return False
    return True


class SamHarness:
    """
    Compatibility Router Facade for deterministic application actions (e.g., open_app).

    ARCHITECTURAL BOUNDARIES & INVARIANTS (Phase G2 Hardening):
    - SamHarness is strictly a routing & compatibility facade helper.
    - SamHarness does NOT execute tools, launch processes, or interact directly with the OS.
    - SamHarness does NOT speak or output TTS responses.
    - SamHarness does NOT own task execution or task state; execution is owned
      strictly and authoritatively by AgentHarness via TaskScheduler.
    - All canonical execution passes through:
      UnifiedInputPipeline -> ConversationTaskRouter -> Orchestrator -> TaskScheduler -> AgentHarness
    """

    def __init__(self, scheduler=None) -> None:
        self._scheduler = scheduler

    def _get_scheduler(self):
        if self._scheduler is None:
            self._scheduler = get_task_scheduler()
        return self._scheduler

    # ------------------------------------------------------------------
    # Task Ownership & Orchestration Decision Layer (Delegated)
    # ------------------------------------------------------------------
    def is_new_command(self, input_text: str) -> Tuple[bool, str, Dict[str, Any]]:
        """
        [DEPRECATED DELEGATE] Task ownership authority belongs strictly to Orchestrator.
        Delegates unconditionally to central Orchestrator.
        """
        from core.orchestrator import get_orchestrator
        return get_orchestrator().is_new_command(input_text)

    def does_input_belong_to_active_task(
        self,
        input_text: str,
        task_context: Optional[Any] = None
    ) -> Tuple[bool, Dict[str, Any], str]:
        """
        [DEPRECATED DELEGATE] Task ownership authority belongs strictly to Orchestrator.
        Delegates unconditionally to central Orchestrator.
        """
        from core.orchestrator import get_orchestrator
        return get_orchestrator().evaluate_task_ownership(input_text, task_context)

    # ------------------------------------------------------------------
    # Lifecycle Stage 1: Context
    # ------------------------------------------------------------------
    def context(
        self,
        command: str,
        metadata: Optional[Dict[str, Any]] = None,
        source: str = "TEXT",
        request_id: Optional[str] = None,
        fast_res: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """Captures input context and metadata."""
        meta = dict(metadata or {})
        res = fast_res or meta.get("fast_res")
        return {
            "command": (command or "").strip(),
            "source": (source or "TEXT").upper(),
            "request_id": request_id,
            "metadata": meta,
            "fast_res": res,
            "timestamp": time.time(),
        }

    # ------------------------------------------------------------------
    # Lifecycle Stage 2: Intent
    # ------------------------------------------------------------------
    def intent(self, ctx: Dict[str, Any], fast_res: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Classifies intent using deterministic fast routing."""
        resolved_fast_res = fast_res or ctx.get("fast_res")
        if not resolved_fast_res:
            cmd = ctx.get("command", "")
            resolved_fast_res = fast_classify_intent(cmd)
        fast_res = resolved_fast_res
        target = ""
        if fast_res.get("plan"):
            target = fast_res["plan"][0].get("target", "")
        return {
            "intent_type": fast_res.get("intent_type", "unknown"),
            "classification": fast_res.get("classification", "COMPLEX"),
            "target": target,
            "required_resources": fast_res.get("required_resources", ["DESKTOP_INPUT"]),
            "raw_plan": fast_res.get("plan", []),
        }

    # ------------------------------------------------------------------
    # Lifecycle Stage 3: Plan
    # ------------------------------------------------------------------
    def plan(self, intent_data: Dict[str, Any]) -> Dict[str, Any]:
        """Formulates deterministic execution plan and expected response."""
        target = intent_data.get("target", "")
        display_name = format_app_display_name(target)
        deterministic_response = f"{display_name} opened."

        plan_steps = intent_data.get("raw_plan") or [{"action": "open_app", "target": target}]
        return {
            "plan": plan_steps,
            "target": target,
            "display_name": display_name,
            "deterministic_response": deterministic_response,
            "required_resources": intent_data.get("required_resources", ["DESKTOP_INPUT"]),
        }

    # ------------------------------------------------------------------
    # Lifecycle Stage 4: Execute
    # ------------------------------------------------------------------
    def execute(
        self,
        ctx: Dict[str, Any],
        plan_data: Dict[str, Any]
    ) -> Task:
        """
        Delegates execution safely to existing TaskScheduler / ExecutiveAgent.
        Passes deterministic_response in task metadata to avoid LLM calls.
        """
        task_metadata = dict(ctx.get("metadata", {}))
        task_metadata["deterministic_response"] = plan_data["deterministic_response"]
        task_metadata["harness_managed"] = True
        task_metadata["execution_route"] = "DETERMINISTIC_COMMAND"
        task_metadata["execution_mode"] = "DIRECT"
        task_metadata["delegate"] = "TaskScheduler"

        task = self._get_scheduler().create_task(
            command=ctx["command"],
            source=ctx.get("source", "TEXT"),
            request_id=ctx.get("request_id"),
            metadata=task_metadata,
            pre_classified_intent="open_app",
            pre_classified_plan=plan_data.get("plan"),
            pre_classified_resources=["DESKTOP_INPUT"],
            pre_classified_classification="ACTION",
        )
        return task

    # ------------------------------------------------------------------
    # Lifecycle Stage 5: Verify (Deprecated Compatibility Helper)
    # Canonical verification is performed by AgentHarness via desktop verifier.
    # ------------------------------------------------------------------
    def verify(self, execution_result: Dict[str, Any]) -> bool:
        """[DEPRECATED] Compatibility helper. Real verification is executed inside AgentHarness."""
        if not isinstance(execution_result, dict):
            return False
        return bool(execution_result.get("success", False) or execution_result.get("verified", False))

    # ------------------------------------------------------------------
    # Lifecycle Stage 6: Respond (Deprecated Compatibility Helper)
    # Canonical user response & speech is produced by TaskScheduler / AgentHarness.
    # ------------------------------------------------------------------
    def respond(self, plan_data: Dict[str, Any], success: bool = True) -> str:
        """[DEPRECATED] Compatibility helper. Real response emission is managed by TaskScheduler."""
        if success:
            return plan_data.get("deterministic_response", "App opened.")
        app_name = plan_data.get("display_name", "App")
        return f"Failed to open {app_name}."

    # ------------------------------------------------------------------
    # Public Gateway for UnifiedInputPipeline
    # ------------------------------------------------------------------
    def can_handle(self, command: str, fast_res: Optional[Dict[str, Any]] = None) -> bool:
        """
        Determines if SamHarness can deterministically handle this command.
        In Phase 1, only 'open_app' commands are handled.
        """
        if not command or not command.strip():
            return False
        res = fast_res or fast_classify_intent(command)
        return res.get("intent_type") == "open_app"

    def handle_open_app(
        self,
        command: str,
        source: str = "TEXT",
        request_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
        fast_res: Optional[Dict[str, Any]] = None
    ) -> Task:
        """
        Executes the open_app flow through the harness stages:
        Context -> Intent -> Plan -> Execute.
        """
        ctx = self.context(command=command, metadata=metadata, source=source, request_id=request_id, fast_res=fast_res)
        intent_data = self.intent(ctx)
        plan_data = self.plan(intent_data)
        logger.info(
            f"[SamHarness] Handling open_app for '{plan_data['display_name']}' "
            f"(deterministic_response='{plan_data['deterministic_response']}')"
        )
        return self.execute(ctx, plan_data)


_harness_instance: Optional[SamHarness] = None


def get_harness() -> SamHarness:
    """Singleton getter for SamHarness."""
    global _harness_instance
    if _harness_instance is None:
        _harness_instance = SamHarness()
    return _harness_instance
