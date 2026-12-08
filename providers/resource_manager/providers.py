"""
Concrete Model Providers adapting local engines, cloud fallback, and deterministic mock providers.
"""

from __future__ import annotations
import time
from typing import Optional, Dict, Any, Callable, Iterator
from logs.logger import logger
from providers.resource_manager.interfaces import IModelProvider
from providers.resource_manager.requests import ModelRequest, ModelRole
from providers.resource_manager.results import ModelResult, ModelResultStatus
from core.cancellation.token import CancellationToken


class MockModelProvider(IModelProvider):
    """
    Deterministic mock provider for unit tests and arbitration verification.
    Provides zero-hardware, ultra-fast test execution.
    """

    def __init__(
        self,
        model_role: ModelRole = ModelRole.FAST_LOCAL,
        model_identifier: Optional[str] = None,
        default_response: str = "Mock model inference response.",
        latency_seconds: float = 0.0,
        fail_with_error: Optional[str] = None,
        fail_error_type: str = "ModelInferenceError",
        streaming_chunks: Optional[list[str]] = None,
    ):
        self._model_role = model_role
        self._model_identifier = model_identifier or (
            "Qwen3-1.7B-int4-ov-mock" if model_role == ModelRole.FAST_LOCAL else "Qwen2.5-VL-7B-int4-mock"
        )
        self.default_response = default_response
        self.latency_seconds = latency_seconds
        self.fail_with_error = fail_with_error
        self.fail_error_type = fail_error_type
        self.streaming_chunks = streaming_chunks
        self._is_resident = True
        self.call_count = 0
        self.history: list[ModelRequest] = []

    def execute(self, request: ModelRequest) -> ModelResult:
        t_start = time.monotonic()
        self.call_count += 1
        self.history.append(request)

        # Simulate latency with cooperative cancellation checks
        if self.latency_seconds > 0:
            step = min(0.01, self.latency_seconds / 5.0)
            elapsed = 0.0
            while elapsed < self.latency_seconds:
                if request.cancellation_token and request.cancellation_token.is_cancelled:
                    dur_ms = (time.monotonic() - t_start) * 1000.0
                    return ModelResult.cancellation_result(
                        request_id=request.request_id,
                        model_role=self._model_role.value,
                        reason=request.cancellation_token.cancellation_reason,
                        inference_duration_ms=dur_ms,
                        provider="MOCK",
                        model_identifier=self._model_identifier,
                    )
                time.sleep(step)
                elapsed += step

        # Check cancellation again before returning
        if request.cancellation_token and request.cancellation_token.is_cancelled:
            dur_ms = (time.monotonic() - t_start) * 1000.0
            return ModelResult.cancellation_result(
                request_id=request.request_id,
                model_role=self._model_role.value,
                reason=request.cancellation_token.cancellation_reason,
                inference_duration_ms=dur_ms,
                provider="MOCK",
                model_identifier=self._model_identifier,
            )

        dur_ms = (time.monotonic() - t_start) * 1000.0

        if self.fail_with_error:
            return ModelResult.failure_result(
                request_id=request.request_id,
                model_role=self._model_role.value,
                error=self.fail_with_error,
                error_type=self.fail_error_type,
                inference_duration_ms=dur_ms,
                provider="MOCK",
                model_identifier=self._model_identifier,
            )

        # Streaming support
        stream_gen = None
        if request.streaming:
            chunks = self.streaming_chunks or [f"chunk_{i} " for i in range(3)]
            def _gen() -> Iterator[str]:
                for c in chunks:
                    if request.cancellation_token and request.cancellation_token.is_cancelled:
                        break
                    yield c
            stream_gen = _gen()

        return ModelResult.success_result(
            request_id=request.request_id,
            model_role=self._model_role.value,
            output=self.default_response,
            duration_ms=dur_ms,
            queue_wait_ms=0.0,
            inference_duration_ms=dur_ms,
            provider="MOCK",
            model_identifier=self._model_identifier,
            telemetry={"mock": True, "call_count": self.call_count},
            stream_generator=stream_gen,
        )

    def is_available(self) -> bool:
        return True

    def get_model_identifier(self) -> str:
        return self._model_identifier

    def is_resident(self) -> bool:
        return self._is_resident


class LocalEngineProvider(IModelProvider):
    """
    Adapts external local-ai HTTP endpoint to the IModelProvider interface.
    Communicates via endpoint without local model weight or OpenVINO dependencies.
    """

    def __init__(self, model_role: ModelRole = ModelRole.FAST_LOCAL, engine: Optional[Any] = None):
        self._model_role = model_role
        self._engine = engine
        self._model_identifier = (
            "Qwen3-1.7B-int4-ov" if model_role == ModelRole.FAST_LOCAL else "Qwen2.5-VL-7B-int4"
        )

    def _get_provider(self):
        try:
            from providers.llm.factory import get_provider
            return get_provider("local")
        except Exception as exc:
            logger.debug(f"[LocalEngineProvider] Could not load local provider client: {exc}")
            return None

    def execute(self, request: ModelRequest) -> ModelResult:
        t_start = time.monotonic()
        prov = self._get_provider()
        if prov is None:
            dur_ms = (time.monotonic() - t_start) * 1000.0
            return ModelResult.failure_result(
                request_id=request.request_id,
                model_role=self._model_role.value,
                error="Local endpoint provider is unavailable in this environment.",
                error_type="EngineUnavailableError",
                inference_duration_ms=dur_ms,
                provider="LOCAL_ENDPOINT",
                model_identifier=self._model_identifier,
            )

        try:
            # Check cancellation
            if request.cancellation_token and request.cancellation_token.is_cancelled:
                dur_ms = (time.monotonic() - t_start) * 1000.0
                return ModelResult.cancellation_result(
                    request_id=request.request_id,
                    model_role=self._model_role.value,
                    reason=request.cancellation_token.cancellation_reason,
                    inference_duration_ms=dur_ms,
                    provider="LOCAL_ENDPOINT",
                    model_identifier=self._model_identifier,
                )

            if self._model_role == ModelRole.FAST_LOCAL or not request.image_input:
                res = prov.chat(
                    prompt=request.prompt,
                    system_instruction=request.system_prompt,
                    temperature=request.temperature or 0.1,
                    model=self._model_identifier,
                )
                output_str = res.get("text", "")
            else:
                res = prov.vision(
                    prompt=request.prompt,
                    image_data=request.image_input,
                    model=self._model_identifier,
                )
                output_str = res.get("text", "")

            dur_ms = (time.monotonic() - t_start) * 1000.0

            return ModelResult.success_result(
                request_id=request.request_id,
                model_role=self._model_role.value,
                output=output_str,
                duration_ms=dur_ms,
                queue_wait_ms=0.0,
                inference_duration_ms=dur_ms,
                provider="LOCAL_ENDPOINT",
                model_identifier=self._model_identifier,
            )
        except Exception as exc:
            dur_ms = (time.monotonic() - t_start) * 1000.0
            return ModelResult.failure_result(
                request_id=request.request_id,
                model_role=self._model_role.value,
                error=str(exc),
                error_type=type(exc).__name__,
                inference_duration_ms=dur_ms,
                provider="LOCAL_ENDPOINT",
                model_identifier=self._model_identifier,
            )

    def is_available(self) -> bool:
        prov = self._get_provider()
        if prov is None:
            return False
        return bool(prov.health())

    def get_model_identifier(self) -> str:
        return self._model_identifier

    def is_resident(self) -> bool:
        return True


class CloudModelProvider(IModelProvider):
    """
    Cloud provider fallback (Gemini 2.5 Flash / OpenRouter).
    Respects rate limiting and cooldowns.
    """

    def __init__(self, model_identifier: str = "gemini-2.5-flash", gateway: Optional[Any] = None):
        self._model_identifier = model_identifier
        self._gateway = gateway
        self._is_resident = False

    def execute(self, request: ModelRequest) -> ModelResult:
        t_start = time.monotonic()
        try:
            # Check cancellation
            if request.cancellation_token and request.cancellation_token.is_cancelled:
                dur_ms = (time.monotonic() - t_start) * 1000.0
                return ModelResult.cancellation_result(
                    request_id=request.request_id,
                    model_role=ModelRole.CLOUD.value,
                    reason=request.cancellation_token.cancellation_reason,
                    inference_duration_ms=dur_ms,
                    provider="CLOUD_GEMINI",
                    model_identifier=self._model_identifier,
                )

            # Lazy import or invoke gateway
            if self._gateway is None:
                from providers.llm.gateway import AIGateway
                self._gateway = AIGateway.get_instance()

            resp = self._gateway.generate_chat_response(
                user_message=request.prompt,
                system_prompt=request.system_prompt,
                max_tokens=request.max_tokens,
                temperature=request.temperature,
            )
            dur_ms = (time.monotonic() - t_start) * 1000.0
            return ModelResult.success_result(
                request_id=request.request_id,
                model_role=ModelRole.CLOUD.value,
                output=str(resp),
                duration_ms=dur_ms,
                queue_wait_ms=0.0,
                inference_duration_ms=dur_ms,
                provider="CLOUD_GEMINI",
                model_identifier=self._model_identifier,
            )
        except Exception as exc:
            dur_ms = (time.monotonic() - t_start) * 1000.0
            return ModelResult.failure_result(
                request_id=request.request_id,
                model_role=ModelRole.CLOUD.value,
                error=str(exc),
                error_type=type(exc).__name__,
                inference_duration_ms=dur_ms,
                provider="CLOUD_GEMINI",
                model_identifier=self._model_identifier,
            )

    def is_available(self) -> bool:
        return True

    def get_model_identifier(self) -> str:
        return self._model_identifier

    def is_resident(self) -> bool:
        return False
