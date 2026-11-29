"""
PydanticAI Model Adapter for SAM LLM Gateway and ModelResourceManager.
providers/llm/pydantic_ai_adapter.py

Enforces:
- Single authoritative provider gateway: Routes through SAM's ModelResourceManager or providers.llm.gateway.
- Provider cooldown enforcement: Checks is_provider_available before dispatch.
- Error classification and sensitive token redaction.
- Zero parallel gateway creation.
"""

from __future__ import annotations

import asyncio
import json
import re
import uuid
from typing import Optional, List, Dict, Any, Callable

from pydantic_ai.models import Model, ModelSettings, ModelRequestParameters
from pydantic_ai.messages import (
    ModelResponse,
    TextPart,
    ToolCallPart,
    ModelMessage,
    ModelRequest,
)

from logs.logger import logger
from providers.llm.gateway import is_provider_available, classify_provider_error, _sanitize_error_msg
from providers.resource_manager.requests import ModelRequest as SamModelRequest, ModelRole, ModelPriority
from providers.resource_manager.interfaces import IModelResourceManager


def sanitize_planner_error(msg: str) -> str:
    """
    Sanitizes raw error messages, redacting tokens, keys, and file paths.
    """
    clean = _sanitize_error_msg(msg)
    clean = re.sub(r"Bearer\s+[A-Za-z0-9\-_\.]+", "[REDACTED_AUTH_TOKEN]", clean)
    clean = re.sub(r"(?:/|[A-Za-z]:[\\/])[\w\-\./\\]*\.(?:json|key|pem|env)", "[REDACTED_PATH]", clean)
    return clean


class SamGatewayModel(Model):
    """
    Authoritative PydanticAI Model adapter that bridges PydanticAI agents to SAM's
    ModelResourceManager and LLM Gateway.

    Guarantees:
    - Reuses SAM's existing provider selection and routing policies.
    - Preserves provider cooldowns via providers.llm.gateway.is_provider_available.
    - Zero parallel gateway creation; delegates model execution to IModelResourceManager.
    - Redacts sensitive credentials from logs and error messages.
    """

    def __init__(
        self,
        model_manager: Optional[IModelResourceManager] = None,
        model_role: ModelRole = ModelRole.HEAVY_LOCAL,
        model_name: str = "sam_gateway_planner",
        system: str = "sam_gateway",
        mock_inference: Optional[Callable] = None,
    ):
        self._model_name = model_name
        self._system = system
        self.model_manager = model_manager
        self.model_role = model_role
        self.mock_inference = mock_inference
        self.call_count = 0
        super().__init__()

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def system(self) -> str:
        return self._system

    async def request(
        self,
        messages: List[ModelMessage],
        model_settings: Optional[ModelSettings],
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        self.call_count += 1

        # 1. Enforce Gateway Provider Cooldown
        if not is_provider_available(self.model_name):
            err_msg = f"Provider '{self.model_name}' is currently in cooldown under gateway policy."
            logger.warning(f"[SamGatewayModel] Dispatch blocked: {err_msg}")
            raise RuntimeError(err_msg)

        # 2. Check for custom mock inference (unit testing / PoC)
        if self.mock_inference is not None:
            return await self.mock_inference(messages, model_settings, model_request_parameters)

        # 3. Assemble system prompt and user prompt from PydanticAI message stream
        system_prompts: List[str] = []
        user_prompts: List[str] = []
        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    content = getattr(part, "content", "")
                    if isinstance(content, str):
                        part_name = type(part).__name__.lower()
                        if "system" in part_name or "instruction" in part_name:
                            system_prompts.append(content)
                        else:
                            user_prompts.append(content)

        combined_system = self._augment_system_with_output_schema(
            "\n\n".join(system_prompts),
            model_request_parameters,
        )
        combined_user = "\n\n".join(user_prompts)

        # 4. Dispatch through SAM's Authoritative ModelResourceManager
        if self.model_manager is not None:
            timeout_s = float(model_settings.timeout) if model_settings and model_settings.timeout else 30.0
            req = SamModelRequest(
                model_role=self.model_role,
                priority=ModelPriority.USER_ACTION,
                prompt=combined_user,
                system_prompt=combined_system,
                timeout=timeout_s,
            )

            # Offload synchronous execution to worker thread to preserve asyncio event loop
            loop = asyncio.get_running_loop()
            res = await loop.run_in_executor(None, self.model_manager.execute_request, req)

            if not res.success:
                sanitized_err = _sanitize_error_msg(res.error or "Model inference failed")
                logger.error(f"[SamGatewayModel] ModelManager inference failed: {sanitized_err}")
                raise RuntimeError(f"ModelManager inference failed: {sanitized_err}")

            return self._build_model_response(res.output or "", model_request_parameters)

        # Production agents use the existing gateway when no resource-manager
        # adapter was injected. Never construct a provider or fallback chain here.
        from providers.llm.gateway import generate_chat, RoutingPolicy
        response = await asyncio.to_thread(
            generate_chat,
            prompt=combined_user,
            system_instruction=combined_system,
            policy=RoutingPolicy.CLOUD_AGENT,
        )
        raw_text = response.get("text", "")
        if not raw_text or len(raw_text) > 262144:
            raise ValueError("Gateway returned empty or oversized agent output")
        return self._build_model_response(raw_text, model_request_parameters)

    @staticmethod
    def _augment_system_with_output_schema(
        system_prompt: str,
        model_request_parameters: Optional[ModelRequestParameters],
    ) -> str:
        """Appends exact PydanticAI output_tools JSON schema to system instructions."""
        if not model_request_parameters or not getattr(model_request_parameters, "output_tools", None):
            return system_prompt
        output_tool = model_request_parameters.output_tools[0]
        schema = getattr(output_tool, "parameters_json_schema", None)
        if not schema:
            return system_prompt
        schema_json = json.dumps(schema, ensure_ascii=True, separators=(",", ":"))
        contract_block = (
            "[STRUCTURED OUTPUT CONTRACT]\n"
            f"Respond ONLY with a single valid JSON object conforming strictly to schema '{output_tool.name}'. "
            "Do NOT wrap the object in extra keys (e.g. 'plan' or 'tasks') or include extra undeclared fields.\n"
            f"JSON Schema: {schema_json}"
        )
        return f"{system_prompt}\n\n{contract_block}".strip() if system_prompt else contract_block

    def _build_model_response(
        self,
        raw_text: str,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        """Converts raw gateway text into a PydanticAI ToolCallPart or TextPart response."""
        if model_request_parameters.output_tools:
            output_tool = model_request_parameters.output_tools[0]
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        output_tool.name,
                        self._extract_json(raw_text),
                        tool_call_id=f"call_out_{uuid.uuid4().hex[:8]}",
                    )
                ],
                model_name=self.model_name,
            )
        return ModelResponse(parts=[TextPart(raw_text)], model_name=self.model_name)

    @staticmethod
    def _extract_json(text: str) -> Dict[str, Any]:
        """Extracts JSON object from model response text with markdown fence stripping."""
        clean = text.strip()
        fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", clean, re.DOTALL)
        if fence_match:
            json_str = fence_match.group(1)
        else:
            brace_match = re.search(r"(\{.*\})", clean, re.DOTALL)
            if brace_match:
                json_str = brace_match.group(1)
            else:
                json_str = clean
        return json.loads(json_str)


__all__ = ["SamGatewayModel"]

