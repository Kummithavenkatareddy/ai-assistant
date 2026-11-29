"""
Canonical WhatsApp Messaging Workflow State Machine for Sam V2.
Consolidated into workflows/whatsapp/workflow.py during Phase E4.

States:
- INIT
- WAITING_FOR_CONTACT
- WAITING_FOR_MESSAGE
- WAITING_CONFIRMATION
- EXECUTING_SEND
- VERIFYING_DELIVERY
- COMPLETED
- FAILED
- CANCELLED
- PAUSED
- INTERRUPTED

CRITICAL ARCHITECTURAL BOUNDARY:
- Inherits from workflows.base.state_machine.BaseWorkflowStateMachine as intentional
  technical debt until the dedicated workflow-base migration phase.
- LangGraph remains subordinate and is used only for checkpointed/resumable execution.
"""

from __future__ import annotations

from typing import Optional, Dict, Any, Set, Tuple

from workflows.base.state_machine import (
    BaseWorkflowStateMachine,
    WorkflowType,
    InvalidWorkflowTransitionError,
)


class WhatsAppWorkflowStateMachine(BaseWorkflowStateMachine):
    """
    Explicit State Machine for WhatsApp Messaging:
    Guarantees deterministic multi-step slot collection, confirmation gating,
    and delivery verification.
    """

    TRANSITIONS = {
        "INIT": {"WAITING_FOR_CONTACT", "WAITING_FOR_MESSAGE", "WAITING_CONFIRMATION", "EXECUTING_SEND"},
        "WAITING_FOR_CONTACT": {"WAITING_FOR_MESSAGE", "WAITING_CONFIRMATION", "CANCELLED"},
        "WAITING_FOR_MESSAGE": {"WAITING_CONFIRMATION", "CANCELLED"},
        "WAITING_CONFIRMATION": {"EXECUTING_SEND", "CANCELLED"},
        "EXECUTING_SEND": {"VERIFYING_DELIVERY", "FAILED", "COMPLETED"},
        "VERIFYING_DELIVERY": {"COMPLETED", "FAILED", "EXECUTING_SEND"},
        "PAUSED": {"WAITING_FOR_CONTACT", "WAITING_FOR_MESSAGE", "WAITING_CONFIRMATION", "EXECUTING_SEND"},
        "INTERRUPTED": {"WAITING_FOR_CONTACT", "WAITING_FOR_MESSAGE", "WAITING_CONFIRMATION", "EXECUTING_SEND"},
        "COMPLETED": set(),
        "FAILED": set(),
        "CANCELLED": set(),
    }

    def __init__(
        self,
        workflow_id: Optional[str] = None,
        goal_id: Optional[str] = None,
        session_id: str = "default_session",
        contact: Optional[str] = None,
        message: Optional[str] = None,
        require_confirmation: bool = True,
    ) -> None:
        slots = {}
        if contact:
            slots["contact"] = contact
        if message:
            slots["message"] = message

        required_slots = ["contact", "message"]
        missing_slots = [s for s in required_slots if s not in slots]

        super().__init__(
            workflow_id=workflow_id,
            goal_id=goal_id,
            session_id=session_id,
            workflow_type=WorkflowType.WHATSAPP,
            initial_state="INIT",
            slots=slots,
            required_slots=required_slots,
            missing_slots=missing_slots,
        )
        self.require_confirmation = require_confirmation
        self._init_workflow()

    def get_allowed_transitions(self) -> Set[str]:
        return self.TRANSITIONS.get(self.current_state, set())

    def _init_workflow(self) -> None:
        """Determines initial state based on missing slots."""
        if "contact" in self.missing_slots:
            self.waiting_for = "contact"
            self.prompt_question = "Who would you like to message?"
            self.transition_to("WAITING_FOR_CONTACT", reason="MISSING_CONTACT_SLOT")
        elif "message" in self.missing_slots:
            self.waiting_for = "message"
            self.prompt_question = f"What message would you like to send to {self.slots.get('contact')}?"
            self.transition_to("WAITING_FOR_MESSAGE", reason="MISSING_MESSAGE_SLOT")
        elif self.require_confirmation:
            self.waiting_for = "confirmation"
            self.prompt_question = f"Send '{self.slots.get('message')}' to {self.slots.get('contact')} on WhatsApp?"
            self.transition_to("WAITING_CONFIRMATION", reason="AWAITING_CONFIRMATION")
        else:
            self.waiting_for = None
            self.prompt_question = None
            self.transition_to("EXECUTING_SEND", reason="ALL_SLOTS_READY")

    def process_input(self, user_input: str) -> Dict[str, Any]:
        """Processes input for WhatsApp multi-turn slots."""
        clean = (user_input or "").strip()
        lower = clean.lower().rstrip(".!?")

        if lower in ("cancel", "abort", "stop", "never mind", "no"):
            self.cancel()
            return {"status": "CANCELLED", "message": "Workflow cancelled by user."}

        if self.current_state == "WAITING_FOR_CONTACT":
            # Direct or extracted contact name
            from capabilities.whatsapp.contact_resolver import is_valid_contact_name
            if is_valid_contact_name(clean):
                self.slots["contact"] = clean
                self.missing_slots = [s for s in self.required_slots if s not in self.slots]
                if "message" in self.missing_slots:
                    self.waiting_for = "message"
                    self.prompt_question = f"What message would you like to send to {clean}?"
                    self.transition_to("WAITING_FOR_MESSAGE", reason="CONTACT_FILLED_AWAITING_MESSAGE")
                elif self.require_confirmation:
                    self.waiting_for = "confirmation"
                    self.prompt_question = f"Send '{self.slots.get('message')}' to {clean} on WhatsApp?"
                    self.transition_to("WAITING_CONFIRMATION", reason="CONTACT_FILLED_AWAITING_CONFIRMATION")
                else:
                    self.waiting_for = None
                    self.prompt_question = None
                    self.transition_to("EXECUTING_SEND", reason="CONTACT_FILLED_READY")
                return {"status": "CONTINUE", "slots": dict(self.slots), "next_state": self.current_state}
            return {"status": "RETRY", "message": "Please specify a valid contact name."}

        elif self.current_state == "WAITING_FOR_MESSAGE":
            if clean:
                self.slots["message"] = clean
                self.missing_slots = [s for s in self.required_slots if s not in self.slots]
                if self.require_confirmation:
                    self.waiting_for = "confirmation"
                    self.prompt_question = f"Send '{clean}' to {self.slots.get('contact')} on WhatsApp?"
                    self.transition_to("WAITING_CONFIRMATION", reason="MESSAGE_FILLED_AWAITING_CONFIRMATION")
                else:
                    self.waiting_for = None
                    self.prompt_question = None
                    self.transition_to("EXECUTING_SEND", reason="MESSAGE_FILLED_READY")
                return {"status": "CONTINUE", "slots": dict(self.slots), "next_state": self.current_state}
            return {"status": "RETRY", "message": "Please specify a message text."}

        elif self.current_state == "WAITING_CONFIRMATION":
            if lower in ("yes", "send it", "confirm", "sure", "ok", "okay", "yeah", "yep", "do it"):
                self.waiting_for = None
                self.prompt_question = None
                self.transition_to("EXECUTING_SEND", reason="CONFIRMATION_ACCEPTED")
                return {"status": "CONTINUE", "slots": dict(self.slots), "next_state": self.current_state}
            else:
                self.cancel()
                return {"status": "CANCELLED", "message": "Confirmation rejected by user."}

        return {"status": "IGNORED", "current_state": self.current_state}

    def get_next_action(self) -> Optional[Dict[str, Any]]:
        if self.current_state == "EXECUTING_SEND":
            return {
                "action": "whatsapp_send",
                "contact": self.slots.get("contact"),
                "message": self.slots.get("message"),
                "platform": "whatsapp",
            }
        return None

    def verify_step(self, action_result: Dict[str, Any]) -> Tuple[bool, str]:
        self.transition_to("VERIFYING_DELIVERY", reason="DELIVERY_VERIFICATION_CHECK")
        success = bool(action_result.get("success", False))
        verified = action_result.get("verified", True)
        if success and verified:
            self.complete(result=action_result)
            return True, "WHATSAPP_DELIVERY_VERIFIED"
        else:
            self.fail(error=str(action_result.get("error") or action_result.get("failure_reason") or "DELIVERY_UNVERIFIED"))
            return False, "WHATSAPP_DELIVERY_FAILED"


__all__ = ["WhatsAppWorkflowStateMachine"]
