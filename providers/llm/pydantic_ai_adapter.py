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
import concurrent.futures
import contextlib
import contextvars
import json
import queue
import re
import threading
import time
import uuid
from typing import Optional, List, Dict, Any, Callable, Iterator, Tuple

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


_SCOPED_CANCEL_TOKEN: contextvars.ContextVar[Optional[Any]] = contextvars.ContextVar(
    "sam_gateway_model_cancel_token",
    default=None,
)


@contextlib.contextmanager
def model_request_cancellation_scope(cancellation_token: Optional[Any]) -> Iterator[None]:
    """Bind a cooperative CancellationToken for PydanticAI SamGatewayModel calls."""
    token = _SCOPED_CANCEL_TOKEN.set(cancellation_token)
    try:
        yield
    finally:
        _SCOPED_CANCEL_TOKEN.reset(token)


MAX_GATEWAY_WORKERS = 8
MAX_GATEWAY_QUEUE = 32


class _BoundedDaemonExecutor:
    """Bounded FIFO/priority executor backed exclusively by daemon worker threads."""

    def __init__(self, max_workers: int = MAX_GATEWAY_WORKERS, max_queue: int = MAX_GATEWAY_QUEUE) -> None:
        self._max_workers = max(1, int(max_workers))
        self._max_queue = max(1, int(max_queue))
        self._queue: "queue.PriorityQueue[Tuple[int, int, Any]]" = queue.PriorityQueue(maxsize=self._max_queue)
        self._lock = threading.Lock()
        self._workers: List[threading.Thread] = []
        self._seq = 0
        self._in_flight = 0
        self._queued = 0
        self._rejected = 0
        self._cancelled_waiters = 0
        self._completed = 0
        self._failed = 0
        self._late_cancelled_discards = 0
        self._peak_workers = 0

    def _ensure_worker_locked(self) -> None:
        self._workers = [t for t in self._workers if t.is_alive()]
        idle_estimate = len(self._workers) - self._in_flight
        if len(self._workers) < self._max_workers and idle_estimate <= 0:
            idx = len(self._workers) + 1
            t = threading.Thread(
                target=self._worker_loop,
                daemon=True,
                name=f"SamGatewayWorker-{idx}",
            )
            t.start()
            self._workers.append(t)
            if len(self._workers) > self._peak_workers:
                self._peak_workers = len(self._workers)

    def _worker_loop(self) -> None:
        while True:
            _prio, _seq, item = self._queue.get()
            with self._lock:
                self._queued = max(0, self._queued - 1)
                self._in_flight += 1
            try:
                fn, args, kwargs, ctx, cancel_tok, resolve_fn, reject_fn = item
                if cancel_tok is not None and getattr(cancel_tok, "is_cancelled", False):
                    with self._lock:
                        self._late_cancelled_discards += 1
                    reject_fn(RuntimeError(getattr(cancel_tok, "cancellation_reason", "") or "Model request cancelled"))
                    continue
                res = ctx.run(fn, *args, **kwargs)
                with self._lock:
                    self._completed += 1
                resolve_fn(res)
            except Exception as exc:
                with self._lock:
                    self._failed += 1
                reject_fn(exc)
            finally:
                with self._lock:
                    self._in_flight = max(0, self._in_flight - 1)
                self._queue.task_done()

    def submit(
        self,
        fn: Callable[..., Any],
        args: tuple,
        kwargs: dict,
        *,
        ctx: contextvars.Context,
        cancellation_token: Optional[Any],
        resolve_fn: Callable[[Any], None],
        reject_fn: Callable[[BaseException], None],
        priority: int = 1,
    ) -> None:
        with self._lock:
            self._seq += 1
            seq = self._seq
            self._ensure_worker_locked()
            try:
                self._queue.put_nowait((int(priority), seq, (fn, args, kwargs, ctx, cancellation_token, resolve_fn, reject_fn)))
                self._queued += 1
            except queue.Full as exc:
                self._rejected += 1
                raise RuntimeError(
                    f"Model gateway worker queue saturated (max_workers={self._max_workers}, max_queue={self._max_queue})"
                ) from exc

    def record_cancelled_waiter(self) -> None:
        with self._lock:
            self._cancelled_waiters += 1

    def record_late_discard(self) -> None:
        with self._lock:
            self._late_cancelled_discards += 1

    def stats(self) -> Dict[str, int]:
        with self._lock:
            alive = sum(1 for t in self._workers if t.is_alive())
            return {
                "max_workers": self._max_workers,
                "max_queue": self._max_queue,
                "alive_workers": alive,
                "peak_workers": self._peak_workers,
                "in_flight": self._in_flight,
                "queued": self._queued,
                "rejected": self._rejected,
                "cancelled_waiters": self._cancelled_waiters,
                "completed": self._completed,
                "failed": self._failed,
                "late_cancelled_discards": self._late_cancelled_discards,
            }


_GATEWAY_EXECUTOR_LOCK = threading.Lock()
_GATEWAY_EXECUTOR: Optional[_BoundedDaemonExecutor] = None


def get_gateway_executor() -> _BoundedDaemonExecutor:
    """Return the shared bounded daemon worker executor for SamGatewayModel."""
    global _GATEWAY_EXECUTOR
    with _GATEWAY_EXECUTOR_LOCK:
        if _GATEWAY_EXECUTOR is None:
            _GATEWAY_EXECUTOR = _BoundedDaemonExecutor()
        return _GATEWAY_EXECUTOR


def get_gateway_executor_stats() -> Dict[str, int]:
    """Return bounded concurrency statistics for gateway model calls."""
    return get_gateway_executor().stats()


def reset_gateway_executor() -> None:
    """Replace global executor cleanly (used in isolated tests)."""
    global _GATEWAY_EXECUTOR
    with _GATEWAY_EXECUTOR_LOCK:
        _GATEWAY_EXECUTOR = None


async def _run_cancellable_daemon_call(
    fn: Callable[..., Any],
    *args: Any,
    _cancellation_token: Optional[Any] = None,
    _priority: int = 1,
    **kwargs: Any,
) -> Any:
    """Runs blocking provider/gateway work on a shared bounded daemon worker pool."""
    if _cancellation_token is not None and getattr(_cancellation_token, "is_cancelled", False):
        raise RuntimeError(getattr(_cancellation_token, "cancellation_reason", "") or "Model request cancelled")

    loop = asyncio.get_running_loop()
    fut = loop.create_future()
    ctx = contextvars.copy_context()
    executor = get_gateway_executor()
    settled = threading.Event()

    def _wake_cancelled(reason: str = "cancelled") -> None:
        if settled.is_set():
            return
        settled.set()
        executor.record_cancelled_waiter()

        def _fail() -> None:
            if not fut.done():
                fut.set_exception(RuntimeError(reason or "Model request cancelled"))

        try:
            loop.call_soon_threadsafe(_fail)
        except Exception:
            pass

    if _cancellation_token is not None and hasattr(_cancellation_token, "register_callback"):
        _cancellation_token.register_callback(_wake_cancelled)

    def _resolve(res: Any) -> None:
        if settled.is_set():
            executor.record_late_discard()
            return
        settled.set()

        def _done() -> None:
            if not fut.done():
                fut.set_result(res)

        try:
            loop.call_soon_threadsafe(_done)
        except Exception:
            pass

    def _reject(exc: BaseException) -> None:
        if settled.is_set():
            executor.record_late_discard()
            return
        settled.set()

        def _done() -> None:
            if not fut.done():
                fut.set_exception(exc)

        try:
            loop.call_soon_threadsafe(_done)
        except Exception:
            pass

    def _on_future_done(done_fut: asyncio.Future) -> None:
        if done_fut.cancelled() and not settled.is_set():
            settled.set()
            executor.record_cancelled_waiter()

    fut.add_done_callback(_on_future_done)

    try:
        executor.submit(
            fn,
            args,
            kwargs,
            ctx=ctx,
            cancellation_token=_cancellation_token,
            resolve_fn=_resolve,
            reject_fn=_reject,
            priority=_priority,
        )
    except Exception:
        settled.set()
        raise

    return await fut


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
        routing_role: Optional[Any] = None,
        routing_policy: Optional[Any] = None,
        privacy_sensitive: bool = False,
    ):
        self._model_name = model_name
        self._system = system
        self.model_manager = model_manager
        self.model_role = model_role
        self.mock_inference = mock_inference
        self.routing_role = routing_role
        self.routing_policy = routing_policy
        self.privacy_sensitive = bool(privacy_sensitive)
        self.call_count = 0
        super().__init__()

    @property
    def model_name(self) -> str:
        return self._model_name

    def resolve_policy(self):
        """Resolves effective gateway RoutingPolicy for this model's role & privacy constraint."""
        from providers.llm.gateway import RoutingPolicy, resolve_policy_for_role

        if self.routing_policy is not None:
            return self.routing_policy
        if self.routing_role is not None:
            return resolve_policy_for_role(self.routing_role, privacy_sensitive=self.privacy_sensitive)
        return RoutingPolicy.CLOUD_AGENT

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

        # 3. Assemble system prompt and user/retry prompt from PydanticAI message stream
        #    (reads msg.instructions, msg.parts including RetryPromptPart, and preserves prior attempt feedback)
        from pydantic_ai.messages import ModelResponse as PydanticModelResponse

        system_prompts: List[str] = []
        user_prompts: List[str] = []
        for msg in messages:
            if isinstance(msg, ModelRequest):
                # PydanticAI v2.x may place @agent.instructions / system text on msg.instructions
                msg_instr = getattr(msg, "instructions", None)
                if isinstance(msg_instr, str) and msg_instr.strip() and msg_instr not in system_prompts:
                    system_prompts.append(msg_instr)
                for part in msg.parts:
                    part_name = type(part).__name__.lower()
                    content = getattr(part, "content", None)
                    if "retry" in part_name:
                        # Preserve schema validation error feedback for retry turns!
                        retry_text = (
                            content if isinstance(content, str)
                            else json.dumps(content, ensure_ascii=True, default=str) if content is not None
                            else ""
                        )
                        if retry_text:
                            user_prompts.append(
                                f"[SCHEMA VALIDATION RETRY FEEDBACK]\nYour previous output was invalid. Fix these errors and return ONLY valid JSON:\n{retry_text}"
                            )
                    elif isinstance(content, str) and content.strip():
                        if "system" in part_name or "instruction" in part_name:
                            system_prompts.append(content)
                        else:
                            user_prompts.append(content)
            elif isinstance(msg, PydanticModelResponse):
                # Summarize prior model output minimally during validation retry turns
                for part in msg.parts:
                    if hasattr(part, "args"):
                        user_prompts.append(f"[PREVIOUS INVALID OUTPUT]: {getattr(part, 'args', '')}")
                    elif hasattr(part, "content") and isinstance(part.content, str) and part.content.strip():
                        user_prompts.append(f"[PREVIOUS OUTPUT]: {part.content[:1200]}")

        combined_system = self._augment_system_with_output_schema(
            "\n\n".join(system_prompts),
            model_request_parameters,
        )
        combined_user = "\n\n".join(user_prompts)

        cancel_tok = _SCOPED_CANCEL_TOKEN.get()
        if cancel_tok is not None and getattr(cancel_tok, "is_cancelled", False):
            raise RuntimeError(getattr(cancel_tok, "cancellation_reason", "") or "Model request cancelled")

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

            # Run on a bounded daemon worker so cancellation/timeout returns promptly without executor-shutdown stalls
            res = await _run_cancellable_daemon_call(
                self.model_manager.execute_request,
                req,
                _cancellation_token=cancel_tok,
            )

            if not res.success:
                sanitized_err = _sanitize_error_msg(res.error or "Model inference failed")
                logger.error(f"[SamGatewayModel] ModelManager inference failed: {sanitized_err}")
                raise RuntimeError(f"ModelManager inference failed: {sanitized_err}")

            return self._build_model_response(res.output or "", model_request_parameters)

        # Production agents use the existing gateway when no resource-manager
        # adapter was injected. Never construct a provider or fallback chain here.
        from providers.llm.gateway import generate_chat
        eff_policy = self.resolve_policy()
        gw_kwargs: Dict[str, Any] = {
            "prompt": combined_user,
            "system_instruction": combined_system,
            "policy": eff_policy,
            "privacy_sensitive": self.privacy_sensitive,
        }
        if model_request_parameters and getattr(model_request_parameters, "output_tools", None):
            gw_kwargs["response_format"] = {"type": "json_object"}
        if self.routing_role is not None:
            gw_kwargs["role"] = self.routing_role
        if cancel_tok is not None:
            gw_kwargs["cancellation_token"] = cancel_tok
        if model_settings and getattr(model_settings, "timeout", None):
            gw_kwargs["timeout"] = (3.5, min(float(model_settings.timeout), 12.0))
        elif getattr(cancel_tok, "_deadline_monotonic", None):
            gw_kwargs["timeout"] = (3.5, 10.0)
        response = await _run_cancellable_daemon_call(
            generate_chat,
            _cancellation_token=cancel_tok,
            **gw_kwargs,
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

