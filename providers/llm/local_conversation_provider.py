"""
Local Conversational LLM Provider Adapter (Phase 2D - Qwen3-4B-Instruct-2507).
providers/llm/local_conversation_provider.py

Connects providers.llm.gateway to the local OpenVINO conversation runtime.
Satisfies BaseProvider contract for conversational reasoning.
"""

from __future__ import annotations

import time
from typing import Optional, Dict, Any, List

from logs.logger import logger
from providers.llm.base import BaseProvider
from core.exceptions import LocalInferenceError
from interaction.voice.local_conversation_runtime import (
    LocalConversationRuntime,
    get_local_conversation_runtime,
)


class LocalConversationProvider(BaseProvider):
    """
    Provider adapter for local Qwen3-4B-Instruct-2507 conversational model.
    """

    def __init__(
        self,
        runtime: Optional[LocalConversationRuntime] = None,
        provider_name: str = "local_conversation",
    ) -> None:
        self.provider_name = provider_name
        self._runtime = runtime

    @property
    def runtime(self) -> LocalConversationRuntime:
        if self._runtime is None:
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
