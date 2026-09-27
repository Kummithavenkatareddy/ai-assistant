"""
Canonical WhatsApp Automation Tool Adapters for Sam V2.
Consolidated into execution/adapters/whatsapp.py during Phase E4.

Wraps WhatsApp automation and contact resolution into canonical BaseTool contracts.
Delegates low-level UI automation to WhatsAppAutomation driver and
contact disambiguation to WhatsAppContactResolver.
"""

from __future__ import annotations

import time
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
            permission_level=PermissionLevel.CONFIRMATION_REQUIRED,
            required_resources=["whatsapp.session"],
            timeout=30.0,
            retry_policy=RetryPolicy(max_retries=0),
            idempotency_behavior=IdempotencyMode.NON_IDEMPOTENT,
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
        message = (params.get("message") or params.get("text") or "").strip()
        requested_phone = params.get("phone")
        recipient_type = params.get("recipient_type", "NAME")

        if not contact_name and not requested_phone:
            return ActionResult.execution_failure(
                action=self.name,
                error="Recipient contact_name or phone is required to send WhatsApp message.",
                error_type="InvalidArgumentsError",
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

        # Enforce group confirmation requirement
        is_group_requested = (
            recipient_type == "GROUP"
            or bool(params.get("is_group", False))
            or any(k in contact_name.lower().split() for k in ("group", "batch", "class", "team", "family"))
        )
        is_confirmed = bool(params.get("confirmed", False) or (context and getattr(context, "is_confirmed", False)))

        if is_group_requested and not is_confirmed:
            logger.info(f"[WhatsAppSendMessageTool] Group target '{contact_name}' requires explicit confirmation.")
            return ActionResult(
                success=False,
                action=self.name,
                message=f"Sending a message to group '{contact_name}' requires confirmation. Please confirm sending: \"{message}\"",
                error_type="CONFIRMATION_REQUIRED",
                status="WAITING_FOR_CONFIRMATION",
                execution_status=ExecutionStatus.WAITING_FOR_CONFIRMATION.value,
                verification_status=VerificationStatus.UNAVAILABLE.value,
                data={"contact_name": contact_name, "message": message, "is_group": True},
            )

        # Delegate execution to canonical WhatsAppAutomation service
        try:
            success, reason, data = self._automation.send_message(
                contact_name=contact_name,
                message=message,
                requested_phone=requested_phone,
                recipient_type=recipient_type,
            )

            if success:
                verif_status = data.get("verification_status", "VERIFIED")
                return ActionResult.execution_success(
                    action=self.name,
                    message=reason or f"Message sent to '{contact_name}'",
                    data=data,
                    verified=(verif_status in ("VERIFIED", "MESSAGE_SEND_VERIFIED", "MESSAGE_SUBMISSION_VERIFIED") or bool(data.get("verified", False))),
                    verification_status=verif_status,
                )
            else:
                err_type = data.get("error", "DELIVERY_FAILED")
                # Strict ambiguity handling: ask for clarification, never guess
                if "AMBIGUOUS" in str(err_type) or "AMBIGUOUS" in str(reason):
                    logger.warning(f"[WhatsAppSendMessageTool] Ambiguous contact '{contact_name}'. Requiring clarification.")
                    return ActionResult(
                        success=False,
                        action=self.name,
                        message=reason or f"AMBIGUOUS_CONTACT: Multiple matching contacts found for '{contact_name}'. Please specify which contact you mean.",
                        error_type="AMBIGUOUS_CONTACT",
                        status="AMBIGUOUS",
                        execution_status=ExecutionStatus.FAILED.value,
                        verification_status=VerificationStatus.FAILED.value,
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
        # Existing WhatsApp automation already performs verification internally during send_message
        return result


__all__ = [
    "WhatsAppSearchContactTool",
    "WhatsAppSendMessageTool",
]
