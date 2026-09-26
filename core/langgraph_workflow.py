"""
LangGraph Workflow Integration for Sam.

Introduces LangGraph ONLY for complex stateful workflows (e.g. WhatsApp messaging)
where explicit graph state and checkpointing provide real architectural value.

CRITICAL ARCHITECTURAL BOUNDARIES:
- Global routing is NOT handled by LangGraph (Orchestrator owns all routing).
- Simple deterministic commands (e.g. open browser, open word) NEVER enter LangGraph.
- Conversation queries NEVER enter LangGraph.
- Microphone, wake word, STT, TTS, permissions, and session context are NOT owned by LangGraph.
- Task ownership is owned authoritatively by the central Orchestrator.
- LangGraph owns ONLY the internal node transitions and checkpointed state within the delegated workflow.
"""

from __future__ import annotations

import time
import uuid
from typing import Optional, Dict, Any, List, Tuple, TypedDict, Literal
from dataclasses import dataclass, field

from logs.logger import logger
from core.pending_interaction import PendingInteraction, get_pending_interaction_manager

try:
    from langgraph.graph import StateGraph, END
    from langgraph.checkpoint.memory import MemorySaver
    HAS_LANGGRAPH = True
except ImportError:
    HAS_LANGGRAPH = False
    StateGraph = None
    END = "__end__"
    MemorySaver = None


class WhatsAppGraphState(TypedDict, total=False):
    """Explicit state representation for WhatsApp LangGraph Workflow."""
    workflow_id: str
    goal_id: str
    session_id: str
    contact: Optional[str]
    message: Optional[str]
    require_confirmation: bool
    status: str  # INIT, WAITING_FOR_CONTACT, WAITING_FOR_MESSAGE, WAITING_CONFIRMATION, EXECUTING_SEND, VERIFYING_DELIVERY, COMPLETED, FAILED, CANCELLED, INTERRUPTED, PAUSED
    previous_status: Optional[str]
    current_step: str
    waiting_for: Optional[str]
    prompt_question: Optional[str]
    required_slots: List[str]
    missing_slots: List[str]
    action_payload: Optional[Dict[str, Any]]
    action_result: Optional[Dict[str, Any]]
    error: Optional[str]
    interrupted: bool
    history: List[Dict[str, Any]]
    created_at: float
    last_activity: float
    expires_at: float


class LangGraphWhatsAppWorkflow:
    """
    LangGraph-backed state machine for WhatsApp Messaging.
    Encapsulates slot resolution, confirmation, sending, and verification graph transitions.
    """

    def __init__(
        self,
        workflow_id: Optional[str] = None,
        goal_id: Optional[str] = None,
        session_id: str = "default_session",
        contact: Optional[str] = None,
        message: Optional[str] = None,
        require_confirmation: bool = True,
        checkpointer: Optional[Any] = None,
    ) -> None:
        self.workflow_id = workflow_id or f"wf_lg_{uuid.uuid4().hex[:8]}"
        self.goal_id = goal_id or f"goal_lg_{uuid.uuid4().hex[:8]}"
        self.session_id = session_id
        self.require_confirmation = require_confirmation

        # Initialize State
        required_slots = ["contact", "message"]
        missing_slots = []
        if not contact:
            missing_slots.append("contact")
        if not message:
            missing_slots.append("message")

        self.state: WhatsAppGraphState = {
            "workflow_id": self.workflow_id,
            "goal_id": self.goal_id,
            "session_id": self.session_id,
            "contact": contact,
            "message": message,
            "require_confirmation": require_confirmation,
            "status": "INIT",
            "previous_status": None,
            "current_step": "init",
            "waiting_for": None,
            "prompt_question": None,
            "required_slots": required_slots,
            "missing_slots": missing_slots,
            "action_payload": None,
            "action_result": None,
            "error": None,
            "interrupted": False,
            "history": [],
            "created_at": time.time(),
            "last_activity": time.time(),
            "expires_at": time.time() + 300.0,
        }

        # Build LangGraph graph if available
        if HAS_LANGGRAPH:
            self.checkpointer = checkpointer or MemorySaver()
            self.graph = self._build_graph().compile(checkpointer=self.checkpointer)
        else:
            self.checkpointer = None
            self.graph = None

        self._run_initial_step()

    @property
    def current_state(self) -> str:
        return self.state.get("status", "INIT")

    @property
    def waiting_for(self) -> Optional[str]:
        return self.state.get("waiting_for")

    @property
    def prompt_question(self) -> Optional[str]:
        return self.state.get("prompt_question")

    @property
    def missing_slots(self) -> List[str]:
        return list(self.state.get("missing_slots", []))

    @property
    def is_terminal(self) -> bool:
        return self.current_state in ("COMPLETED", "FAILED", "CANCELLED")

    @property
    def is_active(self) -> bool:
        return not self.is_terminal and self.current_state not in ("PAUSED", "INTERRUPTED")

    def _build_graph(self) -> StateGraph:
        """Constructs the LangGraph state graph for WhatsApp messaging."""
        builder = StateGraph(WhatsAppGraphState)

        # Nodes
        builder.add_node("init_evaluator", self._node_init_evaluator)
        builder.add_node("ask_contact", self._node_ask_contact)
        builder.add_node("ask_message", self._node_ask_message)
        builder.add_node("ask_confirmation", self._node_ask_confirmation)
        builder.add_node("prepare_send", self._node_prepare_send)
        builder.add_node("verify_delivery", self._node_verify_delivery)
        builder.add_node("complete_workflow", self._node_complete_workflow)
        builder.add_node("cancel_workflow", self._node_cancel_workflow)
        builder.add_node("fail_workflow", self._node_fail_workflow)

        # Edges / Conditional transitions
        builder.set_entry_point("init_evaluator")

        builder.add_conditional_edges(
            "init_evaluator",
            self._route_after_eval,
            {
                "ask_contact": "ask_contact",
                "ask_message": "ask_message",
                "ask_confirmation": "ask_confirmation",
                "prepare_send": "prepare_send",
            }
        )

        builder.add_edge("ask_contact", END)
        builder.add_edge("ask_message", END)
        builder.add_edge("ask_confirmation", END)
        builder.add_edge("prepare_send", END)

        builder.add_conditional_edges(
            "verify_delivery",
            self._route_after_verification,
            {
                "complete_workflow": "complete_workflow",
                "fail_workflow": "fail_workflow",
            }
        )

        builder.add_edge("complete_workflow", END)
        builder.add_edge("cancel_workflow", END)
        builder.add_edge("fail_workflow", END)

        return builder

    # --- LangGraph Nodes ---
    def _node_init_evaluator(self, state: WhatsAppGraphState) -> Dict[str, Any]:
        return {"current_step": "init_evaluator"}

    def _node_ask_contact(self, state: WhatsAppGraphState) -> Dict[str, Any]:
        return {
            "status": "WAITING_FOR_CONTACT",
            "current_step": "ask_contact",
            "waiting_for": "contact",
            "prompt_question": "Who would you like to message?",
        }

    def _node_ask_message(self, state: WhatsAppGraphState) -> Dict[str, Any]:
        contact = state.get("contact", "the contact")
        return {
            "status": "WAITING_FOR_MESSAGE",
            "current_step": "ask_message",
            "waiting_for": "message",
            "prompt_question": f"What message would you like to send to {contact}?",
        }

    def _node_ask_confirmation(self, state: WhatsAppGraphState) -> Dict[str, Any]:
        contact = state.get("contact", "")
        message = state.get("message", "")
        return {
            "status": "WAITING_CONFIRMATION",
            "current_step": "ask_confirmation",
            "waiting_for": "confirmation",
            "prompt_question": f"Send '{message}' to {contact} on WhatsApp?",
        }

    def _node_prepare_send(self, state: WhatsAppGraphState) -> Dict[str, Any]:
        contact = state.get("contact", "")
        message = state.get("message", "")
        payload = {
            "action": "whatsapp_send",
            "contact": contact,
            "message": message,
            "platform": "whatsapp",
        }
        return {
            "status": "EXECUTING_SEND",
            "current_step": "prepare_send",
            "waiting_for": None,
            "prompt_question": None,
            "action_payload": payload,
        }

    def _node_verify_delivery(self, state: WhatsAppGraphState) -> Dict[str, Any]:
        return {
            "status": "VERIFYING_DELIVERY",
            "current_step": "verify_delivery",
        }

    def _node_complete_workflow(self, state: WhatsAppGraphState) -> Dict[str, Any]:
        pim = get_pending_interaction_manager()
        pim.resolve(state.get("goal_id", self.goal_id))
        return {
            "status": "COMPLETED",
            "current_step": "completed",
            "waiting_for": None,
            "prompt_question": None,
        }

    def _node_cancel_workflow(self, state: WhatsAppGraphState) -> Dict[str, Any]:
        pim = get_pending_interaction_manager()
        pim.cancel(state.get("goal_id", self.goal_id))
        return {
            "status": "CANCELLED",
            "current_step": "cancelled",
            "waiting_for": None,
            "prompt_question": None,
        }

    def _node_fail_workflow(self, state: WhatsAppGraphState) -> Dict[str, Any]:
        pim = get_pending_interaction_manager()
        pim.cancel(state.get("goal_id", self.goal_id))
        return {
            "status": "FAILED",
            "current_step": "failed",
            "waiting_for": None,
            "prompt_question": None,
        }

    # --- Routing Conditionals ---
    def _route_after_eval(self, state: WhatsAppGraphState) -> str:
        if not state.get("contact"):
            return "ask_contact"
        elif not state.get("message"):
            return "ask_message"
        elif state.get("require_confirmation", True):
            return "ask_confirmation"
        return "prepare_send"

    def _route_after_verification(self, state: WhatsAppGraphState) -> str:
        res = state.get("action_result") or {}
        success = bool(res.get("success", False))
        verified = res.get("verified", True)
        if success and verified:
            return "complete_workflow"
        return "fail_workflow"

    # --- Execution & Turn Lifecycle ---
    def _run_initial_step(self) -> None:
        if self.graph:
            config = {"configurable": {"thread_id": self.workflow_id}}
            updates = self.graph.invoke(self.state, config=config)
            self.state.update(updates)
        else:
            # Deterministic fallback execution if LangGraph is uninstalled
            route = self._route_after_eval(self.state)
            if route == "ask_contact":
                self.state.update(self._node_ask_contact(self.state))
            elif route == "ask_message":
                self.state.update(self._node_ask_message(self.state))
            elif route == "ask_confirmation":
                self.state.update(self._node_ask_confirmation(self.state))
            else:
                self.state.update(self._node_prepare_send(self.state))

    def process_input(self, user_input: str) -> Dict[str, Any]:
        """Processes user slot continuation and updates LangGraph state."""
        clean = (user_input or "").strip()
        lower = clean.lower().rstrip(".!?")
        self.state["last_activity"] = time.time()

        if lower in ("cancel", "abort", "stop", "never mind", "no"):
            self.cancel()
            return {"status": "CANCELLED", "message": "Workflow cancelled by user."}

        current_status = self.current_state

        if current_status == "WAITING_FOR_CONTACT":
            from core.orchestrator import is_valid_contact_name
            if is_valid_contact_name(clean):
                self.state["contact"] = clean
                self.state["missing_slots"] = [s for s in self.state["required_slots"] if not self.state.get(s)]
                if self.graph:
                    config = {"configurable": {"thread_id": self.workflow_id}}
                    next_route = "ask_message" if not self.state.get("message") else ("ask_confirmation" if self.require_confirmation else "prepare_send")
                    node_fn = getattr(self, f"_node_{next_route}")
                    self.state.update(node_fn(self.state))
                else:
                    if not self.state.get("message"):
                        self.state.update(self._node_ask_message(self.state))
                    elif self.require_confirmation:
                        self.state.update(self._node_ask_confirmation(self.state))
                    else:
                        self.state.update(self._node_prepare_send(self.state))
                return {"status": "CONTINUE", "slots": {"contact": self.state["contact"], "message": self.state.get("message")}, "next_state": self.current_state}
            return {"status": "RETRY", "message": "Please specify a valid contact name."}

        elif current_status == "WAITING_FOR_MESSAGE":
            if clean:
                self.state["message"] = clean
                self.state["missing_slots"] = [s for s in self.state["required_slots"] if not self.state.get(s)]
                if self.require_confirmation:
                    self.state.update(self._node_ask_confirmation(self.state))
                else:
                    self.state.update(self._node_prepare_send(self.state))
                return {"status": "CONTINUE", "slots": {"contact": self.state["contact"], "message": self.state["message"]}, "next_state": self.current_state}
            return {"status": "RETRY", "message": "Please specify message text."}

        elif current_status == "WAITING_CONFIRMATION":
            if lower in ("yes", "send it", "confirm", "sure", "ok", "okay", "yeah", "yep", "do it"):
                self.state.update(self._node_prepare_send(self.state))
                return {"status": "CONTINUE", "slots": {"contact": self.state["contact"], "message": self.state["message"]}, "next_state": self.current_state}
            else:
                self.cancel()
                return {"status": "CANCELLED", "message": "Confirmation rejected by user."}

        return {"status": "IGNORED", "current_state": self.current_state}

    def get_next_action(self) -> Optional[Dict[str, Any]]:
        if self.current_state == "EXECUTING_SEND":
            return self.state.get("action_payload")
        return None

    def verify_step(self, action_result: Dict[str, Any]) -> Tuple[bool, str]:
        self.state["action_result"] = action_result
        self.state.update(self._node_verify_delivery(self.state))
        route = self._route_after_verification(self.state)
        if route == "complete_workflow":
            self.state.update(self._node_complete_workflow(self.state))
            return True, "WHATSAPP_DELIVERY_VERIFIED"
        else:
            self.state["error"] = str(action_result.get("error") or action_result.get("failure_reason") or "DELIVERY_FAILED")
            self.state.update(self._node_fail_workflow(self.state))
            return False, f"WHATSAPP_DELIVERY_FAILED: {self.state['error']}"

    def interrupt(self) -> None:
        self.state["previous_status"] = self.current_state
        self.state["status"] = "INTERRUPTED"
        self.state["interrupted"] = True

    def resume(self) -> None:
        if self.state.get("interrupted") and self.state.get("previous_status"):
            self.state["status"] = self.state["previous_status"]
            self.state["interrupted"] = False

    def cancel(self) -> None:
        self.state.update(self._node_cancel_workflow(self.state))

    def to_pending_interaction(self) -> PendingInteraction:
        return PendingInteraction(
            goal_id=self.goal_id,
            task_id=self.workflow_id,
            session_id=self.session_id,
            question=self.prompt_question or "",
            prompt_question=self.prompt_question or "",
            missing_slots=list(self.missing_slots),
            required_slots=list(self.state.get("required_slots", [])),
            known_entities={
                "contact": self.state.get("contact"),
                "message": self.state.get("message"),
                "platform": "whatsapp",
            },
            action="whatsapp_send",
            current_state=self.current_state,
            waiting_for=self.waiting_for,
            created_at=self.state.get("created_at", time.time()),
            expires_at=self.state.get("expires_at", time.time() + 300.0),
            status=self.current_state,
            resolved=self.is_terminal,
        )

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.state)
