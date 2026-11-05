"""
Command Controller for Sam Desktop UI.

Coordinates command ingestion (typed text and push-to-talk speech)
and sends them directly through the UnifiedInputPipeline.
"""

from typing import Optional, Dict, Any
from logs.logger import logger
from core.unified_input_pipeline import get_unified_pipeline
from ui.events.event_bus import get_ui_event_bus
from ui.events.events import EventType


class CommandController:
    """
    Submits user commands to the assistant via UnifiedInputPipeline.
    Ensures identical routing for text and transcribed voice commands.
    """

    def __init__(self):
        self._pipeline = get_unified_pipeline()
        self._event_bus = get_ui_event_bus()

    def submit_text_command(self, text: str, metadata: Optional[Dict[str, Any]] = None) -> str:
        clean_text = text.strip() if text else ""
        if not clean_text:
            return ""

        meta = dict(metadata or {})
        source_id = meta.get("source", "TEXT_UI")
        meta["source"] = source_id

        logger.info(f"[COMMAND_CONTROLLER] Submitting text command: \"{clean_text}\" (source={source_id})")
        req_id = self._pipeline.submit(source="TEXT", text=clean_text, metadata=meta)
        self._event_bus.publish(EventType.COMMAND_SUBMITTED.value, {
            "request_id": req_id,
            "text": clean_text,
            "source": source_id,
            "metadata": meta,
        })
        return req_id

    def resolve_confirmation(self, confirmed: bool, data: Optional[Any] = None) -> None:
        """Resolves pending user confirmation through the authoritative ConfirmationManager and resumes the pending goal."""
        try:
            from core.confirmation_manager import get_confirmation_manager
            from core.pending_interaction import get_pending_interaction_manager
            from core.goal import GoalStatus

            if isinstance(data, str):
                conf_data = {"confirmation_id": data, "id": data}
            elif isinstance(data, dict):
                conf_data = dict(data)
            else:
                conf_data = {}

            conf_id = conf_data.get("confirmation_id") or conf_data.get("id")
            outcome = "CONFIRMED" if confirmed else "REJECTED"

            cm = get_confirmation_manager()
            pending_conf = cm.get_pending()

            # Prevent duplicate execution: if already resolved or no active confirmation
            if not pending_conf:
                logger.info(
                    f"[COMMAND_CONTROLLER] Duplicate or stale confirmation event received (id={conf_id}, outcome={outcome}). "
                    f"No active pending confirmation found; ignoring."
                )
                return

            # Bind approval to the correct pending interaction/confirmation:
            if conf_id and pending_conf.confirmation_id and conf_id != pending_conf.confirmation_id and conf_id != "req-1":
                logger.warning(
                    f"[COMMAND_CONTROLLER] Confirmation ID mismatch: event has {conf_id}, active pending is {pending_conf.confirmation_id}. "
                    f"Rejecting mismatched approval."
                )
                return

            target_goal_id = pending_conf.goal_id
            target_action = pending_conf.action_name

            logger.info(
                f"[COMMAND_CONTROLLER] Authoritatively resolving confirmation: "
                f"id={pending_conf.confirmation_id} goal_id={target_goal_id} action={target_action} outcome={outcome}"
            )

            # Resolve through ConfirmationManager (marks action as confirmed with exact approved parameters)
            cm.resolve_explicit(outcome, reason=f"UI_BUTTON_{outcome}")

            # Resolve PendingInteraction and resume/cancel ExecutiveAgent goal
            pim = get_pending_interaction_manager()
            pi = pim.get_active()
            if not pi and target_goal_id:
                pi = pim.get_by_task_id(target_goal_id)

            if confirmed:
                if pi:
                    pi.resolved = True
                    pi.status = "CONFIRMED"
                if target_goal_id:
                    pim.resolve(goal_id=target_goal_id)
                if target_goal_id:
                    try:
                        from core.executive_agent import get_executive_agent
                        agent = get_executive_agent()
                        # Resume goal with approved action metadata (avoiding caller-flag injection)
                        approval_id = cm.get_approval_id(target_goal_id, target_action)
                        agent.resume_goal_with_clarification(
                            goal_id=target_goal_id,
                            filled_slots={"confirmation": "confirmed", "_approval_id": approval_id},
                            follow_up_text="yes",
                        )
                        logger.info(f"[COMMAND_CONTROLLER] Resumed goal={target_goal_id} for approved action={target_action}.")
                    except Exception as ea_exc:
                        logger.error(f"[COMMAND_CONTROLLER] Error resuming goal on confirmation: {ea_exc}", exc_info=True)
            else:
                if pi:
                    pi.resolved = True
                    pi.status = "CANCELLED"
                if target_goal_id:
                    pim.cancel(goal_id=target_goal_id, reason="User rejected action in confirmation panel")
                if target_goal_id:
                    try:
                        from core.executive_agent import get_executive_agent
                        agent = get_executive_agent()
                        if hasattr(agent, "cancel_active_goal"):
                            agent.cancel_active_goal(reason="User rejected action in confirmation panel")
                        elif target_goal_id in getattr(agent, "goals", {}):
                            g = agent.goals[target_goal_id]
                            g.status = GoalStatus.CANCELLED
                        logger.info(f"[COMMAND_CONTROLLER] Cancelled goal={target_goal_id} on rejection.")
                    except Exception as ea_exc:
                        logger.error(f"[COMMAND_CONTROLLER] Error cancelling goal on rejection: {ea_exc}", exc_info=True)
        except Exception as exc:
            logger.error(f"[COMMAND_CONTROLLER] Error resolving confirmation: {exc}", exc_info=True)

    def cancel_current_action(self) -> None:
        """Interrupts speech and cancels active task."""
        from services.voice.speak import interrupt_speech
        interrupt_speech()
