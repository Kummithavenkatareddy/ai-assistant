"""
External Local AI Provider.

Connects Sam to an external local-ai inference server via HTTP (OpenAI-compatible protocol).
Does NOT load local model weights, does NOT initialize OpenVINO, does NOT touch model files.
"""

from __future__ import annotations

import os
from typing import Optional, Dict, Any, List

from logs.logger import logger
from providers.llm.base import BaseProvider
from providers.llm.adapters import OpenAICompatibleAdapter, ProviderStatus, LLMResponse
from config.settings import get_local_llm_endpoint, get_local_llm_model, get_local_llm_api_key
from core.exceptions import LocalInferenceError


class LocalProvider(BaseProvider):
    """
    Client adapter communicating with the standalone external local-ai endpoint.
    """

    def __init__(
        self,
        endpoint: Optional[str] = None,
        default_model: Optional[str] = None,
        provider_name: str = "local"
    ) -> None:
        self.provider_name = provider_name
        self.endpoint = endpoint or get_local_llm_endpoint()
        self.default_model = default_model or get_local_llm_model()
        self.api_key = get_local_llm_api_key()
        self.adapter = OpenAICompatibleAdapter(
            provider_name=self.provider_name,
            endpoint=self.endpoint,
            default_model=self.default_model,
            api_key=self.api_key,
            timeout=float(os.getenv("LOCAL_INFERENCE_TIMEOUT_SEC", "30")),
        )

    def close(self) -> None:
        """Closes underlying OpenAICompatibleAdapter HTTP session."""
        if getattr(self, "adapter", None) is not None and hasattr(self.adapter, "close"):
            try:
                self.adapter.close()
            except Exception:
                pass

    def _refresh_adapter(self) -> None:
        current_endpoint = get_local_llm_endpoint()
        current_model = get_local_llm_model()
        current_key = get_local_llm_api_key()
        if (
            current_endpoint != self.adapter.endpoint
            or current_model != self.adapter.default_model
            or current_key != self.adapter.api_key
        ):
            self.close()
            self.endpoint = current_endpoint
            self.default_model = current_model
            self.api_key = current_key
            self.adapter = OpenAICompatibleAdapter(
                provider_name="local",
                endpoint=self.endpoint,
                default_model=self.default_model,
                api_key=self.api_key,
                timeout=float(os.getenv("LOCAL_INFERENCE_TIMEOUT_SEC", "30")),
            )

    def chat(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        temperature: float = 0.1,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        self._refresh_adapter()
        target_model = model or self.default_model

        logger.info(
            f"[LocalProvider] Sending chat request to external endpoint: {self.endpoint} (model: {target_model})"
        )
        response: LLMResponse = self.adapter.chat(
            prompt=prompt,
            system_instruction=system_instruction,
            temperature=temperature,
            model=target_model,
            **kwargs
        )

        if not response.success:
            err_msg = response.error or "Unknown local endpoint error"
            logger.warning(f"[LocalProvider] Local endpoint inference failed: {err_msg}")
            raise LocalInferenceError(f"Local inference failed: {err_msg}")

        return {
            "text": response.response_text,
            "model": f"local:{response.model}",
            "tier": "LOCAL_ENDPOINT",
            "usage": response.usage,
            "latency_ms": response.latency_ms,
            "endpoint": response.endpoint,
        }

    def vision(
        self,
        prompt: str,
        image_data: Any,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        self._refresh_adapter()
        target_model = model or "Qwen2.5-VL-7B-int4"

        logger.info(
            f"[LocalProvider] Sending vision request to external endpoint: {self.endpoint} (model: {target_model})"
        )
        response: LLMResponse = self.adapter.vision(
            prompt=prompt,
            image_data=image_data,
            model=target_model,
            **kwargs
        )

        if not response.success:
            err_msg = response.error or "Unknown local vision error"
            logger.warning(f"[LocalProvider] Local vision inference failed: {err_msg}")
            raise LocalInferenceError(f"Local vision failed: {err_msg}")

        return {
            "text": response.response_text,
            "model": f"local-vl:{response.model}",
            "tier": "LOCAL_ENDPOINT",
            "usage": response.usage,
            "latency_ms": response.latency_ms,
            "endpoint": response.endpoint,
        }

    def embeddings(
        self,
        text: str,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        raise NotImplementedError("Local embeddings not implemented; cascading to cloud embeddings.")

    def health(self) -> bool:
        """Checks if the external local inference server is reachable."""
        self._refresh_adapter()
        status, _ = self.adapter.check_availability(timeout=1.5)
        return status in (ProviderStatus.AVAILABLE, ProviderStatus.DEGRADED)

    def get_status(self) -> ProviderStatus:
        self._refresh_adapter()
        status, _ = self.adapter.check_availability(timeout=1.5)
        return status

    def available_models(self) -> List[str]:
        return ["Qwen3-1.7B-int4-ov", "Qwen2.5-VL-7B-int4", "Qwen2.5-14B-Instruct-int4"]
