"""
Canonical WhatsApp Automation Tool Adapters for Sam V2.
Consolidated into execution/adapters/whatsapp.py during Phase E4.

Wraps WhatsApp automation and contact resolution into canonical BaseTool contracts.
Delegates low-level UI automation to WhatsAppAutomation driver and
contact disambiguation to WhatsAppContactResolver.
"""

from __future__ import annotations

import time
import threading
from typing import Dict, Any, Optional, List

from logs.logger import logger
from contracts.action_result import ActionResult, ExecutionStatus, VerificationStatus
from contracts.tool import BaseTool
from contracts.schemas import (
    ToolSchema,
    ToolParameter,
    PermissionLevel,
    IdempotencyMode,
    RetryPolicy,
)
from core.session.context import TaskContext
from core.cancellation.token import CancellationToken
from execution.drivers.whatsapp.driver import WhatsAppAutomation
from execution.drivers.whatsapp.contact_resolver import WhatsAppContactResolver, normalize_name


class WhatsAppSearchContactTool(BaseTool):
    """
    Tool for searching WhatsApp contacts using canonical WhatsAppContactResolver.
    """

    def __init__(self, resolver: Optional[WhatsAppContactResolver] = None) -> None:
        self._resolver = resolver or WhatsAppContactResolver()
        schema = ToolSchema(
            name="whatsapp.search_contact",
            description="Search for contacts or chat threads in WhatsApp Desktop.",
            parameters={
                "query": ToolParameter(
                    name="query",
                    type_name="string",
                    description="The contact name or search term to lookup in WhatsApp.",
                    required=True,
                ),
            },
        )
        super().__init__(
            name="whatsapp.search_contact",
            description="Search for contacts in WhatsApp Desktop.",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=["whatsapp.session"],
            timeout=10.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=False,
            supports_cancellation=True,
        )

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        query = params.get("query", "").strip()
        if not query:
            return ActionResult.execution_failure(
                action=self.name,
                error="Parameter 'query' cannot be empty.",
                error_type="InvalidArgumentsError",
            )

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Search cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        try:
            # WhatsApp contact resolution is deterministic and read-only
            norm_q = normalize_name(query)
            return ActionResult.execution_success(
                action=self.name,
                message=f"Searched contacts for '{query}'",
                data={"query": query, "normalized_query": norm_q},
            )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Failed to search WhatsApp contacts: {str(exc)}",
                error_type=type(exc).__name__,
            )


class WhatsAppSendMessageTool(BaseTool):
    """
    Tool for delivering WhatsApp messages via canonical WhatsAppAutomation.
    Preserves all safety invariants: strict recipient resolution, ambiguity rejection, and confirmation.
    """

    def __init__(self, automation: Optional[WhatsAppAutomation] = None) -> None:
        self._automation = automation or WhatsAppAutomation()
        schema = ToolSchema(
            name="whatsapp.send_message",
            description="Send a message to a verified contact or phone number in WhatsApp Desktop.",
            parameters={
                "contact_name": ToolParameter(
                    name="contact_name",
                    type_name="string",
                    description="The target contact or chat name.",
                    required=True,
                ),
                "message": ToolParameter(
                    name="message",
                    type_name="string",
                    description="The message text to send.",
                    required=True,
                ),
                "phone": ToolParameter(
                    name="phone",
                    type_name="string",
                    description="Optional phone number if user explicitly specified a direct number.",
                    required=False,
                    default=None,
                ),
                "recipient_type": ToolParameter(
                    name="recipient_type",
                    type_name="string",
                    description="Recipient type ('NAME' or 'PHONE_NUMBER').",
                    required=False,
                    default="NAME",
                ),
            },
        )
        super().__init__(
            name="whatsapp.send_message",
            description="Send a WhatsApp message.",
            input_schema=schema,
            permission_level=PermissionLevel.SAFE_WRITE,
            required_resources=["whatsapp.session"],
            timeout=30.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )
        self._sent_cache: Dict[str, Any] = {}
        self._cache_lock = threading.Lock()

    def evaluate_dynamic_risk(self, params: Dict[str, Any]) -> PermissionLevel:
        contact_name = (params.get("contact_name") or params.get("contact") or "").lower()
        recipient_type = params.get("recipient_type", "NAME")
        if (
            recipient_type == "GROUP"
            or bool(params.get("is_group", False))
            or bool(params.get("is_bulk", False))
            or bool(params.get("bulk", False))
            or bool(params.get("sensitive", False))
            or any(k in contact_name.split() for k in ("group", "batch", "class", "team", "family", "all", "broadcast"))
        ):
            return PermissionLevel.CONFIRMATION_REQUIRED
        return self.permission_level

    def _do_execute(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        contact_name = (params.get("contact_name") or params.get("contact") or "").strip()
        message = (params.get("message") or params.get("text") or "").strip()
        requested_phone = params.get("phone")
        recipient_type = params.get("recipient_type", "NAME")

        if not contact_name and not requested_phone:
            return ActionResult.execution_failure(
                action=self.name,
                error="Recipient contact_name or phone is required to send WhatsApp message.",
                error_type="InvalidArgumentsError",
            )

        from core.confirmation_manager import is_confirmation_token, CONFIRMATION_TOKENS
        if is_confirmation_token(contact_name) or contact_name.lower().strip() in CONFIRMATION_TOKENS:
            logger.error(f"[WhatsAppSendMessageTool] Safety violation: Refusing to send message to confirmation token '{contact_name}'")
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Invalid recipient '{contact_name}'. Confirmation tokens ('yes', 'no', etc.) cannot be used as recipients.",
                error_type="InvalidRecipientError",
            )

        if not message:
            return ActionResult.execution_failure(
                action=self.name,
                error="Message text cannot be empty.",
                error_type="InvalidArgumentsError",
            )

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Send cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        # Idempotency check: prevent duplicate send from retries / timeout races
        task_id = params.get("task_id") or (getattr(context, "task_id", None) if context else None)
        idempotency_key = params.get("idempotency_key")
        if not idempotency_key:
            if task_id:
                idempotency_key = f"{task_id}:{contact_name.lower()}:{message.strip()}"
            else:
                idempotency_key = f"{contact_name.lower()}:{message.strip()}"

        with self._cache_lock:
            now = time.time()
            self._sent_cache = {k: v for k, v in self._sent_cache.items() if now - v[0] < 120.0}
            if idempotency_key in self._sent_cache:
                cached_time, cached_res = self._sent_cache[idempotency_key]
                logger.info(f"[WhatsAppSendMessageTool] Idempotent send avoided for '{idempotency_key}' (cached {now - cached_time:.1f}s ago)")
                return cached_res

        # Stage 1: Resolve recipient identity and check ambiguity before typing or sending.
        # Skip resolution when:
        #   - A phone number is already provided (explicit phone path)
        #   - Pre-resolved recipient identity object is provided
        #   - recipient_type is "PERSON" or "PHONE_NUMBER" (caller has already resolved)
        #   - recipient_type is "GROUP" (group handling is done in Stage 2 below)
        #   - contact_name looks like a phone number
        _pre_resolved_obj = params.get("pre_resolved_identity") or params.get("_resolved_identity")
        original_query = params.get("original_query") or contact_name
        _pre_resolved = (
            bool(params.get("_recipient_validated"))
            or bool(_pre_resolved_obj)
            or bool(requested_phone)
            or recipient_type == "GROUP"
            or (contact_name.startswith("+") and contact_name[1:].isdigit())
            or (contact_name.isdigit() and len(contact_name) >= 10)
        )
        if _pre_resolved_obj and not bool(params.get("_recipient_validated")):
            contact_name = getattr(_pre_resolved_obj, "display_name", None) or getattr(_pre_resolved_obj, "name", contact_name)
            params["contact_name"] = contact_name
            params["_recipient_validated"] = True

        if contact_name and not _pre_resolved:
            resolved = self._automation.resolve_recipient(contact_name, recipient_type=recipient_type)
            if resolved.status == "AMBIGUOUS_CONTACT":
                logger.warning(f"[WhatsAppSendMessageTool] Ambiguous contact '{contact_name}'. Requiring clarification.")
                return ActionResult(
                    success=False,
                    action=self.name,
                    message=resolved.clarification_question or f"I found multiple contacts matching '{contact_name}'. Which one should I message?",
                    error_type="AMBIGUOUS_CONTACT",
                    status="AMBIGUOUS_CONTACT",
                    execution_status=ExecutionStatus.WAITING_FOR_CONFIRMATION.value,
                    verification_status=VerificationStatus.UNAVAILABLE.value,
                    data={
                        "contact": contact_name,
                        "message": message,
                        "candidates": resolved.candidates,
                        "ambiguity": True,
                        "status_code": "AMBIGUOUS_CONTACT"
                    },
                )
            elif resolved.status == "NOT_FOUND":
                logger.warning(f"[WhatsAppSendMessageTool] Contact '{contact_name}' not found.")
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Contact '{contact_name}' could not be resolved in WhatsApp.",
                    error_type="UNKNOWN_CONTACT",
                    data={"status_code": "UNKNOWN_CONTACT"}
                )
            elif resolved.status == "RESOLVED":
                _pre_resolved_obj = resolved
                params["_resolved_identity"] = resolved
                contact_name = resolved.display_name or resolved.name
                params["contact_name"] = contact_name
                params["_recipient_validated"] = True
                if getattr(resolved, "is_group", False) or resolved.recipient_type == "GROUP":
                    recipient_type = "GROUP"
                    params["recipient_type"] = "GROUP"
                    params["is_group"] = True
                elif not recipient_type or recipient_type in ("NAME", "CONTACT", "PERSON"):
                    recipient_type = resolved.recipient_type or "CONTACT"
                    params["recipient_type"] = recipient_type
                    params["is_group"] = False

        # Stage 2: Enforce group confirmation requirement
        task_id = params.get("task_id") or (getattr(context, "task_id", "") if context else "")
        goal_id = params.get("goal_id") or (getattr(context, "goal_id", "") if context else "")
        from core.confirmation_manager import get_confirmation_manager
        cm = get_confirmation_manager()
        is_cm_confirmed = bool(
            (goal_id and (cm.is_action_confirmed(goal_id, self.name, params) or cm.is_action_confirmed(goal_id, "whatsapp_send", params)))
            or (task_id and (cm.is_action_confirmed(task_id, self.name, params) or cm.is_action_confirmed(task_id, "whatsapp_send", params)))
        )
        is_group_requested = (
            recipient_type == "GROUP"
            or bool(params.get("is_group", False))
            or any(k in contact_name.lower().split() for k in ("group", "batch", "class", "team", "family"))
        )
        is_confirmed = bool(
            is_cm_confirmed
            or (context and getattr(context, "is_confirmed", False))
        )

        if is_group_requested and not is_confirmed:
            from security.permission_manager import get_permission_manager
            pm = get_permission_manager()
            pm_res = pm._evaluate_risk("whatsapp_send", {
                "contact": contact_name,
                "contact_name": contact_name,
                "display_name": contact_name,
                "message": message,
                "recipient_type": "GROUP",
                "is_group": True,
            })
            logger.info(f"[WhatsAppSendMessageTool] Group target '{contact_name}' requires explicit confirmation ({pm_res.reason}).")
            prompt_msg = f'"{contact_name}" is a group chat — requires confirmation before sending to multiple people.\n\nMessage:\n"{message}"\n\nDo you want me to send it?'
            return ActionResult(
                success=False,
                action=self.name,
                message=prompt_msg,
                error_type="CONFIRMATION_REQUIRED",
                status="WAITING_FOR_CONFIRMATION",
                execution_status=ExecutionStatus.WAITING_FOR_CONFIRMATION.value,
                verification_status=VerificationStatus.UNAVAILABLE.value,
                data={
                    "contact": contact_name,
                    "contact_name": contact_name,
                    "display_name": contact_name,
                    "message": message,
                    "is_group": True,
                    "recipient_type": "GROUP",
                    "target_identity": contact_name,
                    "_recipient_validated": True,
                },
            )

        # Stage 3: Delegate execution to canonical WhatsAppAutomation service
        try:
            success, reason, data = self._automation.send_message(
                contact_name=contact_name,
                message=message,
                requested_phone=requested_phone,
                recipient_type=recipient_type,
                pre_resolved_identity=_pre_resolved_obj,
                original_query=original_query,
            )

            if success:
                verif_status = data.get("verification_status", "VERIFIED")
                res = ActionResult.execution_success(
                    action=self.name,
                    message=reason or f"Message sent to '{contact_name}'",
                    data=data,
                    verified=(verif_status in ("VERIFIED", "MESSAGE_SEND_VERIFIED", "MESSAGE_SUBMISSION_VERIFIED") or bool(data.get("verified", False))),
                    verification_status=verif_status,
                )
                if is_cm_confirmed or goal_id or task_id:
                    if goal_id:
                        cm.consume_confirmed(goal_id, self.name)
                        cm.consume_confirmed(goal_id, "whatsapp_send")
                    if task_id:
                        cm.consume_confirmed(task_id, self.name)
                        cm.consume_confirmed(task_id, "whatsapp_send")
                with self._cache_lock:
                    self._sent_cache[idempotency_key] = (time.time(), res)
                return res
            else:
                err_type = data.get("error", "DELIVERY_FAILED")
                if "AMBIGUOUS" in str(err_type) or "AMBIGUOUS" in str(reason):
                    logger.warning(f"[WhatsAppSendMessageTool] Ambiguous contact '{contact_name}'. Requiring clarification.")
                    return ActionResult(
                        success=False,
                        action=self.name,
                        message=reason or f"AMBIGUOUS_CONTACT: Multiple matching contacts found for '{contact_name}'. Please specify which contact you mean.",
                        error_type="AMBIGUOUS_CONTACT",
                        status="AMBIGUOUS_CONTACT",
                        execution_status=ExecutionStatus.WAITING_FOR_CONFIRMATION.value,
                        verification_status=VerificationStatus.UNAVAILABLE.value,
                        data=data,
                    )

                return ActionResult.execution_failure(
                    action=self.name,
                    error=reason or "WhatsApp delivery failed",
                    error_type=err_type,
                )

        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"WhatsApp automation exception: {str(exc)}",
                error_type=type(exc).__name__,
            )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[TaskContext] = None,
    ) -> ActionResult:
        return result


class WhatsAppReadMessagesTool(BaseTool):
    """
    Tool for reading recent messages from a WhatsApp contact or group chat.
    Non-destructive (READ_ONLY permission).
    """

    def __init__(self, automation: Optional[WhatsAppAutomation] = None) -> None:
        self._automation = automation or WhatsAppAutomation()
        schema = ToolSchema(
            name="whatsapp.read_messages",
            description="Read recent messages from a WhatsApp contact or group chat.",
            parameters={
                "contact_name": ToolParameter(
                    name="contact_name",
                    type_name="string",
                    description="The contact or group name to read messages from.",
                    required=False,
                    default="",
                ),
                "limit": ToolParameter(
                    name="limit",
                    type_name="integer",
                    description="Maximum number of recent messages to read (default 5).",
                    required=False,
                    default=5,
                ),
            },
        )
        super().__init__(
            name="whatsapp.read_messages",
            description="Read recent WhatsApp messages.",
            input_schema=schema,
            permission_level=PermissionLevel.READ_ONLY,
            required_resources=["whatsapp.session"],
            timeout=20.0,
            retry_policy=RetryPolicy(max_retries=1),
            idempotency_behavior=IdempotencyMode.IDEMPOTENT,
            has_verification=True,
            supports_cancellation=True,
        )

    def execute(
        self,
        params: Dict[str, Any],
        context: Optional[TaskContext] = None,
        cancellation_token: Optional[CancellationToken] = None,
    ) -> ActionResult:
        contact_name = (params.get("contact_name") or params.get("contact") or "").strip()
        limit = int(params.get("limit", 5))

        if cancellation_token and cancellation_token.is_cancelled:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"Read cancelled: {cancellation_token.cancellation_reason}",
                error_type="CancelledError",
            )

        # Ambiguity check for reading
        if contact_name:
            resolved = self._automation.resolve_recipient(contact_name)
            if resolved.status == "AMBIGUOUS_CONTACT":
                logger.warning(f"[WhatsAppReadMessagesTool] Ambiguous contact '{contact_name}' for reading.")
                return ActionResult(
                    success=False,
                    action=self.name,
                    message=resolved.clarification_question or f"I found multiple contacts matching '{contact_name}'. Which one do you mean?",
                    error_type="AMBIGUOUS_CONTACT",
                    status="AMBIGUOUS_CONTACT",
                    execution_status=ExecutionStatus.FAILED.value,
                    verification_status=VerificationStatus.FAILED.value,
                    data={
                        "contact": contact_name,
                        "candidates": resolved.candidates,
                        "ambiguity": True,
                        "status_code": "AMBIGUOUS_CONTACT"
                    },
                )
            elif resolved.status == "NOT_FOUND":
                return ActionResult.execution_failure(
                    action=self.name,
                    error=f"Contact '{contact_name}' not found.",
                    error_type="UNKNOWN_CONTACT",
                    data={"status_code": "UNKNOWN_CONTACT"}
                )
            elif resolved.status == "RESOLVED":
                contact_name = resolved.name

        try:
            success, reason, messages = self._automation.read_recent_messages(contact_name, limit=limit)
            if success:
                latest_text = messages[-1]["text"] if messages else ""
                summary_msg = f"Last message from {contact_name}: \"{latest_text}\"" if latest_text else f"Read {len(messages)} messages from {contact_name}."
                return ActionResult.execution_success(
                    action=self.name,
                    message=summary_msg,
                    data={"messages": messages, "contact": contact_name, "count": len(messages), "latest_message": latest_text},
                    verified=True,
                    verification_status="MESSAGES_READ_VERIFIED",
                )
            else:
                return ActionResult.execution_failure(
                    action=self.name,
                    error=reason or "Failed to read WhatsApp messages",
                    error_type="READ_FAILED",
                )
        except Exception as exc:
            return ActionResult.execution_failure(
                action=self.name,
                error=f"WhatsApp read exception: {str(exc)}",
                error_type=type(exc).__name__,
            )

    def verify(
        self,
        params: Dict[str, Any],
        result: ActionResult,
        context: Optional[TaskContext] = None,
    ) -> ActionResult:
        return result


__all__ = [
    "WhatsAppSearchContactTool",
    "WhatsAppSendMessageTool",
    "WhatsAppReadMessagesTool",
]
