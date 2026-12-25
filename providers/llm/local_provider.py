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
from config.settings import (
    get_local_endpoint_1,
    get_local_endpoint_2,
    get_local_inference_timeout,
    get_local_llm_api_key,
    get_local_model_1,
    get_local_model_2,
)
from core.exceptions import LocalInferenceError


class LocalProvider(BaseProvider):
    """
    Client adapter communicating with standalone external local-ai / OVMS HTTP endpoints.
    Supports independent reasoning (local_1) and vision (local_2) endpoints cleanly.
    """

    def __init__(
        self,
        endpoint: Optional[str] = None,
        default_model: Optional[str] = None,
        provider_name: str = "local"
    ) -> None:
        self.provider_name = provider_name.lower().strip()
        self._explicit_endpoint = endpoint.rstrip("/") if endpoint else None
        self._explicit_model = default_model
        self.endpoint = self._explicit_endpoint or self._resolve_endpoint()
        self.default_model = self._explicit_model or self._resolve_model()
        self.api_key = get_local_llm_api_key()
        self.adapter = OpenAICompatibleAdapter(
            provider_name=self.provider_name,
            endpoint=self.endpoint,
            default_model=self.default_model,
            api_key=self.api_key,
            timeout=get_local_inference_timeout(),
        )

    def _resolve_endpoint(self) -> str:
        if self.provider_name in ("local_2", "local_vision"):
            return get_local_endpoint_2()
        return get_local_endpoint_1()

    def _resolve_model(self) -> str:
        if self.provider_name in ("local_2", "local_vision"):
            return get_local_model_2()
        return get_local_model_1()

    def close(self) -> None:
        """Closes underlying OpenAICompatibleAdapter HTTP session."""
        if getattr(self, "adapter", None) is not None and hasattr(self.adapter, "close"):
            try:
                self.adapter.close()
            except Exception:
                pass

    def _refresh_adapter(self) -> None:
        current_endpoint = self._resolve_endpoint() if self._explicit_endpoint is None else self._explicit_endpoint
        current_model = self._resolve_model() if self._explicit_model is None else self._explicit_model
        current_key = get_local_llm_api_key()
        current_timeout = get_local_inference_timeout()
        if (
            current_endpoint != self.adapter.endpoint
            or current_model != self.adapter.default_model
            or current_key != self.adapter.api_key
            or current_timeout != self.adapter.default_timeout
        ):
            self.close()
            self.endpoint = current_endpoint
            self.default_model = current_model
            self.api_key = current_key
            self.adapter = OpenAICompatibleAdapter(
                provider_name=self.provider_name,
                endpoint=self.endpoint,
                default_model=self.default_model,
                api_key=self.api_key,
                timeout=current_timeout,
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
        target_model = model or self.default_model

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
        self._refresh_adapter()
        try:
            resp = self.adapter._session.get(
                f"{self.endpoint}/models",
                headers=self.adapter._get_headers(),
                timeout=2.0,
            )
            if resp.status_code == 200:
                ids = [str(m.get("id")) for m in resp.json().get("data", []) if isinstance(m, dict) and m.get("id")]
                if ids:
                    return ids
        except Exception:
            pass
        return [self.default_model]
