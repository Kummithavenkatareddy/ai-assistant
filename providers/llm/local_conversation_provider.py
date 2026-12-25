"""
Local Conversational LLM Provider Adapter (Phase 2D - Qwen3-4B-Instruct-2507).
providers/llm/local_conversation_provider.py

Connects providers.llm.gateway to the local OpenVINO conversation runtime.
Satisfies BaseProvider contract for conversational reasoning.
"""

from __future__ import annotations

import threading
import time
from typing import Optional, Dict, Any, List

from logs.logger import logger
from providers.llm.base import BaseProvider
from core.exceptions import LocalInferenceError
from interaction.voice.local_conversation_runtime import (
    LocalConversationRuntime,
    get_local_conversation_runtime,
)


class _ExternalReasoningRuntimeProxy:
    """Routes local conversational/decision calls over HTTP (`local_1`) with zero in-process weights."""

    def __init__(self, provider_key: str = "local_1") -> None:
        self._provider_key = provider_key
        self._lock = threading.Lock()
        self._provider: Optional[Any] = None

    def _get_provider(self) -> Any:
        with self._lock:
            if self._provider is None:
                from providers.llm.local_provider import LocalProvider
                self._provider = LocalProvider(provider_name=self._provider_key)
            return self._provider

    def close(self) -> None:
        with self._lock:
            prov = self._provider
            self._provider = None
        if prov is not None and hasattr(prov, "close"):
            try:
                prov.close()
            except Exception:
                pass

    @property
    def model_name(self) -> str:
        from config.settings import get_local_model_1
        return get_local_model_1()

    @property
    def active_device(self) -> str:
        return "EXTERNAL_HTTP"

    def is_ready(self) -> bool:
        try:
            return bool(self._get_provider().health())
        except Exception:
            return False

    def generate(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        max_new_tokens: int = 512,
        temperature: float = 0.3,
        cancellation_token: Optional[Any] = None,
        streamer_callback: Optional[Any] = None,
        wait_timeout: Optional[float] = None,
    ) -> str:
        if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
            return ""

        if wait_timeout is None:
            from config.settings import get_local_inference_timeout
            eff_timeout = float(get_local_inference_timeout())
        else:
            eff_timeout = max(1.0, float(wait_timeout))

        res = self._get_provider().chat(
            prompt=prompt,
            system_instruction=system_instruction,
            temperature=temperature,
            max_tokens=max_new_tokens,
            timeout=eff_timeout,
        )
        if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
            logger.info("[_ExternalReasoningRuntimeProxy] Discarding response after cancellation.")
            return ""
        txt = str(res.get("text") or "")
        if callable(streamer_callback) and txt:
            streamer_callback(txt)
        return txt


class LocalConversationProvider(BaseProvider):
    """
    Provider adapter for local Qwen3-4B-Instruct-2507 conversational model.
    Uses external OVMS endpoint (`local_1`) when external endpoint mode is active,
    preserving in-process OpenVINO `LocalConversationRuntime` behind rollback toggle.
    """

    def __init__(
        self,
        runtime: Optional[LocalConversationRuntime] = None,
        provider_name: str = "local_conversation",
    ) -> None:
        self.provider_name = provider_name
        self._runtime = runtime

    @property
    def runtime(self) -> Any:
        if self._runtime is None:
            from config.settings import is_external_local_endpoint_enabled
            if is_external_local_endpoint_enabled():
                self._runtime = _ExternalReasoningRuntimeProxy("local_1")
            else:
                self._runtime = get_local_conversation_runtime()
        return self._runtime

    def chat(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        temperature: float = 0.3,
        model: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """
        Executes conversational inference via LocalConversationRuntime.
        """
        cancellation_token = kwargs.get("cancellation_token")
        streamer_callback = kwargs.get("streamer_callback") or kwargs.get("on_text_chunk")
        latency_request_id = kwargs.get("latency_request_id")
        max_new_tokens = int(kwargs.get("max_new_tokens", 512))

        chunks_streamed = 0
        first_token_marked = False

        def _wrapped_streamer(chunk: str) -> None:
            nonlocal chunks_streamed, first_token_marked
            if chunk:
                chunks_streamed += 1
                if not first_token_marked:
                    first_token_marked = True
                    if latency_request_id:
                        try:
                            from core.latency_instrumentation import mark  # noqa: PLC0415
                            mark(latency_request_id, "MODEL_FIRST_TOKEN")
                        except Exception:
                            pass
            if callable(streamer_callback):
                streamer_callback(chunk)

        logger.info(
            f"[LocalConversationProvider] Executing chat request with '{self.runtime.model_name}' "
            f"on device='{self.runtime.active_device}'"
        )
        t0 = time.time()

        try:
            eff_cb = (
                _wrapped_streamer
                if latency_request_id
                else streamer_callback
            )
            resp_text = self.runtime.generate(
                prompt=prompt,
                system_instruction=system_instruction,
                max_new_tokens=max_new_tokens,
                temperature=temperature,
                cancellation_token=cancellation_token,
                streamer_callback=eff_cb,
            )
        except Exception as exc:
            logger.warning(f"[LocalConversationProvider] Local conversation inference error: {exc}")
            raise LocalInferenceError(f"Local conversational inference failed: {exc}") from exc

        duration_ms = (time.time() - t0) * 1000
        prompt_words = len(prompt.split())
        resp_words = len(resp_text.split())

        return {
            "text": resp_text,
            "model": f"local:{self.runtime.model_name}",
            "tier": "LOCAL_CONVERSATION",
            "streamed": bool(chunks_streamed > 0 or (not latency_request_id and callable(streamer_callback))),
            "chunks_streamed": chunks_streamed,
            "usage": {
                "prompt_tokens": prompt_words,
                "completion_tokens": resp_words,
                "total_tokens": prompt_words + resp_words,
            },
            "latency_ms": duration_ms,
        }

    def vision(
        self,
        prompt: str,
        image_data: Any,
        model: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        raise NotImplementedError(
            "Local conversational model (Qwen3-4B-Instruct) does not process vision."
        )

    def embeddings(
        self,
        text: str,
        model: Optional[str] = None,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        raise NotImplementedError(
            "Local conversational model does not generate embeddings."
        )

    def health(self) -> bool:
        return self.runtime.is_ready()

    def available_models(self) -> List[str]:
        return [self.runtime.model_name]
