import os
import re
import time
from enum import Enum
from typing import Optional, Dict, Any, List, Union, Tuple
from logs.logger import logger
from providers.llm.factory import get_provider

class RoutingPolicy(str, Enum):
    CLOUD_AGENT = "cloud_agent"
    LOCAL_VISION_AGENT = "local_vision_agent"
    EMBEDDING = "embedding"
    FAST_LOCAL = "fast_local"
    HEAVY_LOCAL = "heavy_local"
    CONVERSATIONAL = "conversational"


class RoutingRole(str, Enum):
    """Role-aware model routing classifications across SAM subsystems."""
    INTENT_ROUTING = "intent_routing"
    CONVERSATIONAL_CHAT = "conversational_chat"
    TASK_PLANNING = "task_planning"
    EXECUTION_STEP = "execution_step"
    VERIFICATION = "verification"
    SUMMARIZATION = "summarization"
    MEMORY_EXTRACTION = "memory_extraction"


def resolve_policy_for_role(
    role: "RoutingRole | str",
    *,
    privacy_sensitive: bool = False,
) -> "RoutingPolicy":
    """Map an explicit agent/subsystem role and privacy sensitivity to a RoutingPolicy."""
    role_val = role.value if isinstance(role, RoutingRole) else str(role or "").lower().strip()
    if role_val in (RoutingRole.INTENT_ROUTING.value, RoutingRole.CONVERSATIONAL_CHAT.value):
        return RoutingPolicy.CONVERSATIONAL
    if privacy_sensitive:
        return RoutingPolicy.CONVERSATIONAL
    if role_val in (RoutingRole.SUMMARIZATION.value, RoutingRole.MEMORY_EXTRACTION.value):
        return RoutingPolicy.FAST_LOCAL
    if role_val in (RoutingRole.TASK_PLANNING.value, RoutingRole.EXECUTION_STEP.value, RoutingRole.VERIFICATION.value):
        return RoutingPolicy.CLOUD_AGENT
    return RoutingPolicy.CLOUD_AGENT

_provider_cooldowns: Dict[str, float] = {}

def set_provider_cooldown(provider_name: str, duration_seconds: float, reason: str = "") -> None:
    """Sets a temporary cooldown period for a provider."""
    p = provider_name.lower().strip()
    _provider_cooldowns[p] = time.time() + duration_seconds
    logger.warning(
        f"[AI Gateway] Provider '{p}' cooldown set for {duration_seconds:.1f}s. Reason: {reason}"
    )

def is_provider_available(provider_name: str) -> bool:
    """Checks if a provider is currently available (not in cooldown)."""
    p = provider_name.lower().strip()
    cooldown_until = _provider_cooldowns.get(p, 0.0)
    if time.time() < cooldown_until:
        return False
    return True

def disable_provider(provider_name: str, reason: str = "") -> None:
    """
    Backward-compatible wrapper: sets a 60-second cooldown on the provider.
    No longer permanently blacklists a provider for the entire session.
    """
    set_provider_cooldown(provider_name, 60.0, reason=reason)

def reset_provider_cooldowns() -> None:
    """Resets all provider cooldowns (useful for tests and recovery)."""
    _provider_cooldowns.clear()

def _sanitize_error_msg(msg: str) -> str:
    """Removes sensitive tokens or API keys from error messages."""
    for key_env in ("OPENROUTER_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "XAI_API_KEY"):
        val = os.getenv(key_env, "").strip("'\" \t\r\n")
        if val:
            msg = msg.replace(val, "[REDACTED]")
    return msg

def classify_provider_error(exc: Exception) -> Tuple[str, int]:
    """
    Centralized provider error classifier (Part 8).
    Returns (error_type, http_status).
    """
    err_str = str(exc).lower()

    # Determine HTTP status code
    http_status = getattr(exc, "status_code", None)
    if not http_status and hasattr(exc, "response") and getattr(exc, "response", None) is not None:
        http_status = getattr(exc.response, "status_code", 0)
    if not http_status:
        for code in (401, 403, 404, 408, 429, 500, 502, 503, 504, 402):
            if f" {code}" in err_str or f"http {code}" in err_str or f"{code} " in err_str:
                http_status = code
                break

    if http_status == 400 or "unsupported" in err_str or "context length" in err_str or "maximum context" in err_str:
        if "context" in err_str or "token" in err_str:
            return "CONTEXT_LENGTH_EXCEEDED", http_status or 400
        return "BAD_REQUEST", http_status or 400
    if http_status == 401 or "unauthorized" in err_str or "invalid api key" in err_str or "permission_denied" in err_str:
        return "AUTH_FAILURE", 401
    if http_status == 403 or "forbidden" in err_str:
        return "FORBIDDEN", 403
    if http_status == 404 or "model_not_found" in err_str or "not found" in err_str:
        return "MODEL_NOT_FOUND", 404
    if http_status == 408:
        return "TIMEOUT", 408
    if http_status == 429 or "rate limit" in err_str or "quota exceeded" in err_str or "resource_exhausted" in err_str:
        return "RATE_LIMIT", 429
    if http_status == 500 or "internal server error" in err_str:
        return "SERVER_ERROR", 500
    if http_status == 502 or "bad gateway" in err_str:
        return "BAD_GATEWAY", 502
    if http_status == 503 or "service unavailable" in err_str or "unavailable" in err_str:
        return "UNAVAILABLE", 503
    if http_status == 504 or "gateway timeout" in err_str:
        return "GATEWAY_TIMEOUT", 504
    if "connection refused" in err_str or "10061" in err_str or "offline" in err_str or "endpoint_unavailable" in err_str:
        return "ENDPOINT_UNAVAILABLE", 0
    if "dns" in err_str or "network" in err_str or "name resolution" in err_str:
        return "NETWORK_FAILURE", 0
    if "timeout" in err_str or "timed out" in err_str or "deadline_exceeded" in err_str:
        return "TIMEOUT", 408
    if "json" in err_str or "decode" in err_str or "parse error" in err_str or "invalid_response" in err_str:
        return "INVALID_RESPONSE", 0
    if http_status == 402 or "payment required" in err_str or "insufficient_credits" in err_str:
        return "BILLING_402", 402

    return "GENERAL_ERROR", http_status or 0


def _classify_error(exc: Exception) -> str:
    err_type, _ = classify_provider_error(exc)
    return err_type.lower()


def _get_fallback_queue(
    requested_provider: Optional[str] = None,
    policy: Optional[Union[RoutingPolicy, str]] = None,
) -> List[str]:
    """
    Constructs provider fallback queue according to routing policy, model profile, & global LLM mode.
    Enforces:
      - CLOUD mode / CLOUD_ONLY: no local providers unless requested explicitly under non-CLOUD mode.
      - STRICT_OFFLINE / allow_cloud_fallback=False: local endpoints only (never cloud).
      - Paid fallback (OpenAI) disabled by default unless SAM_ALLOW_PAID_FALLBACK / settings enabled.
    """
    from config.settings import (
        get_explicit_env_llm_mode,
        get_explicit_env_model_profile,
        get_llm_mode,
        get_model_profile,
        get_reasoning_fallback_order,
        get_vision_fallback_order,
        is_cloud_inference_allowed,
        is_paid_fallback_enabled,
    )
    llm_mode = get_llm_mode()  # "CLOUD", "LOCAL_FIRST", or "CLOUD_FIRST"
    profile = get_model_profile()
    env_profile = get_explicit_env_model_profile()
    env_llm_mode = get_explicit_env_llm_mode()
    cloud_allowed = is_cloud_inference_allowed()
    paid_allowed = is_paid_fallback_enabled()
    force_exclude_local = (
        profile == "CLOUD_ONLY"
        or (llm_mode == "CLOUD" and profile in ("LEGACY", "CLOUD_ONLY"))
        or (env_llm_mode == "CLOUD" and not env_profile)
    )

    if isinstance(policy, str):
        try:
            policy = RoutingPolicy(policy.lower().strip())
        except ValueError:
            policy = None

    req = requested_provider.lower().strip() if requested_provider else None

    # Base ordering based on explicit model profile first, then legacy global mode policy
    if policy == RoutingPolicy.CONVERSATIONAL:
        base_order = ["local_conversation", "gemini", "openrouter"] if cloud_allowed else ["local_conversation", "local_1"]
    elif profile in ("SEPARATE_LOCAL", "UNIFIED_MULTIMODAL", "LOCAL_REASONING_CLOUD_VISION", "STRICT_OFFLINE"):
        if policy == RoutingPolicy.LOCAL_VISION_AGENT:
            base_order = list(get_vision_fallback_order())
        elif policy == RoutingPolicy.EMBEDDING:
            base_order = ["gemini", "openrouter"] if cloud_allowed else []
        else:
            base_order = list(get_reasoning_fallback_order())
    elif profile == "CLOUD_ONLY" or llm_mode == "CLOUD":
        # Strictly NO local model in CLOUD mode for chat, vision, or embedding
        base_order = ["openrouter", "gemini", "xai"]
        if policy == RoutingPolicy.LOCAL_VISION_AGENT:
            base_order = ["gemini", "openrouter", "xai"]
        elif policy == RoutingPolicy.EMBEDDING:
            base_order = ["gemini", "openrouter"]
        if paid_allowed and "openai" not in base_order:
            base_order.append("openai")
    elif llm_mode == "LOCAL_FIRST":
        if policy == RoutingPolicy.LOCAL_VISION_AGENT:
            base_order = ["local_2", "local_1", "gemini", "openrouter", "xai"]
        elif policy == RoutingPolicy.EMBEDDING:
            base_order = ["gemini", "openrouter"]
        else:
            base_order = ["local_1", "local_2", "openrouter", "gemini", "xai"]
        if paid_allowed and "openai" not in base_order:
            base_order.append("openai")
    else:  # CLOUD_FIRST
        if policy == RoutingPolicy.LOCAL_VISION_AGENT:
            base_order = ["gemini", "openrouter", "xai", "local_2", "local_1"]
        elif policy == RoutingPolicy.EMBEDDING:
            base_order = ["gemini", "openrouter"]
        else:
            base_order = ["openrouter", "gemini", "xai", "local_1", "local_2"]
        if paid_allowed and "openai" not in base_order:
            base_order.append("openai")

    local_set = ("local", "local_1", "local_2", "local_conversation", "offline", "ollama")

    # Reorder if requested_provider is provided
    if req:
        if req in ("grok", "xai"):
            req = "xai"
        if req == "openai" and not paid_allowed:
            req = None
        elif not cloud_allowed and req not in local_set:
            req = None
        if req:
            if req in base_order:
                base_order.remove(req)
                base_order.insert(0, req)
            elif not (force_exclude_local and req in local_set):
                base_order.insert(0, req)

    # Filter according to API key presence, cloud permission, paid gate & mode
    candidate_queue: List[str] = []
    for p in base_order:
        if not cloud_allowed and p not in local_set:
            continue
        if p == "local_conversation":
            candidate_queue.append(p)
            continue
        if (force_exclude_local and profile != "STRICT_OFFLINE") and p in ("local", "local_1", "local_2", "offline", "ollama"):
            continue
        if p == "openrouter" and not os.getenv("OPENROUTER_API_KEY"):
            continue
        if p == "gemini" and not os.getenv("GEMINI_API_KEY"):
            continue
        if p in ("xai", "grok") and not os.getenv("XAI_API_KEY"):
            continue
        if p == "openai" and (not paid_allowed or not os.getenv("OPENAI_API_KEY")):
            continue
        if p not in candidate_queue:
            candidate_queue.append(p)

    # Filter out cooled-down providers
    available_queue = [p for p in candidate_queue if is_provider_available(p)]
    if available_queue:
        return available_queue

    # If all candidates are in cooldown, return candidate_queue to attempt rather than failing outright
    if not cloud_allowed:
        return candidate_queue or (["local_2", "local_1"] if policy == RoutingPolicy.LOCAL_VISION_AGENT else ["local_1"])
    return candidate_queue or (["gemini"] if llm_mode == "CLOUD" else (["local_conversation"] if policy == RoutingPolicy.CONVERSATIONAL else ["local_1"]))


def _contains_secret_or_credential(text: Optional[str]) -> bool:
    """Checks specifically for credentials/keys that must never leave the device in any prompt mode."""
    if not text or not isinstance(text, str):
        return False
    for pat in (
        r"(?i)(?:api[_-]?key|secret|token|password|auth|bearer)\s*[:=]\s*['\"]?([a-zA-Z0-9_\-\.]{10,})['\"]?",
        r"sk-[a-zA-Z0-9]{16,}",
        r"ghp_[a-zA-Z0-9]{16,}",
        r"AIza[0-9A-Za-z-_]{30,}",
        r"-----BEGIN (?:RSA )?PRIVATE KEY-----",
        r"(?i)bearer\s+[a-zA-Z0-9_\-\.]{16,}",
    ):
        if re.search(pat, text):
            return True
    return False


def _is_private_or_secret_payload(text: Optional[str]) -> bool:
    """Checks whether text contains credentials/secrets or private user preference/clarification content."""
    if not text or not isinstance(text, str):
        return False
    if _contains_secret_or_credential(text):
        return True
    for pat in (
        r"(?i)\bpreference\.[a-z0-9_]+\b",
        r"\[MEMORY_CLARIFICATION_PROMPT\]|\[PRIVATE_MEMORY_TURN_REDACTED\]",
        r"(?i)\b(?:my\s+(?:preferred|favorite|favourite|default)\s+[a-z0-9_ ]+|actually[,\s]+i\s+prefer|i\s+prefer\s+|remember\s+(?:that\s+)?my\s+|updated\s+your\s+.+?\s+preference|which\s+exact\s+.+?\s+value|preference\s+phrase\s+was\s+(?:incomplete|ambiguous))\b",
    ):
        if re.search(pat, text):
            return True
    return False


def generate_chat(
    prompt: str,
    system_instruction: Optional[str] = None,
    temperature: float = 0.1,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    policy: Optional[Union[RoutingPolicy, str]] = None,
    **kwargs
) -> Dict[str, Any]:
    """
    Entry point for all text generation/chat requests.
    Defaults to CLOUD_AGENT policy: OpenRouter -> Gemini -> Failure.
    Never cascades to LocalProvider for cloud agent reasoning.
    """
    if policy is None:
        role = kwargs.pop("role", None)
        priv = bool(kwargs.get("privacy_sensitive", False))
        if role is not None:
            policy = resolve_policy_for_role(role, privacy_sensitive=priv)
        else:
            env_provider = os.getenv("AI_PROVIDER", "").lower().strip()
            if (provider and provider.lower().strip() in ("local", "offline", "ollama")) or env_provider in ("local", "offline", "ollama"):
                policy = RoutingPolicy.LOCAL_VISION_AGENT
            else:
                policy = RoutingPolicy.CLOUD_AGENT

    allow_cloud_fallback = bool(kwargs.pop("allow_cloud_fallback", True))
    privacy_sensitive = bool(kwargs.pop("privacy_sensitive", False))
    fallback_queue = _get_fallback_queue(requested_provider=provider, policy=policy)
    start_time = time.time()
    last_exc = None

    from core.request_context import get_request_id, get_request_metadata, is_foreground, generate_request_id
    latency_request_id = kwargs.get("request_id") or get_request_id() or generate_request_id("req" if is_foreground() else "bg")
    is_bg = not is_foreground()
    meta = get_request_metadata()

    req_source = kwargs.get("source") or meta.get("source") or ("BACKGROUND" if is_bg else "VOICE")
    req_trigger = kwargs.get("trigger") or meta.get("trigger") or ("BACKGROUND_TASK" if is_bg else "USER_COMMAND")
    req_user_initiated = kwargs.get("user_initiated") if kwargs.get("user_initiated") is not None else (
        meta.get("user_initiated") if meta.get("user_initiated") is not None else (not is_bg)
    )
    req_session_id = kwargs.get("session_id") or meta.get("session_id") or ""
    req_reason = kwargs.get("reason") or meta.get("reason") or ""

    has_secret_payload = _contains_secret_or_credential(prompt) or _contains_secret_or_credential(system_instruction)
    has_sensitive_payload = has_secret_payload or _is_private_or_secret_payload(prompt) or _is_private_or_secret_payload(system_instruction)
    mixed_priv_meta = bool(meta.get("privacy_sensitive") or meta.get("mixed_provenance_private"))
    if (
        has_secret_payload
        or (
            has_sensitive_payload
            and (
                str(req_source).upper() == "BACKGROUND"
                or "BACKGROUND" in str(req_trigger).upper()
                or privacy_sensitive
                or mixed_priv_meta
            )
        )
    ):
        logger.warning(
            f"[AI_GATEWAY] Blocked background/private cloud LLM egress due to sensitive/private payload (request_id={latency_request_id})."
        )
        privacy_sensitive = True
        allow_cloud_fallback = False

    if privacy_sensitive or not allow_cloud_fallback:
        local_providers = ("local_conversation", "local_1", "local_2", "ollama", "local")
        fallback_queue = [p for p in fallback_queue if p in local_providers]
        if (
            not fallback_queue
            and str(req_source).upper() != "BACKGROUND"
            and not (has_secret_payload and policy == RoutingPolicy.CLOUD_AGENT)
        ):
            fallback_queue = ["local_conversation"]
        if not fallback_queue:
            return {
                "text": "",
                "content": "",
                "status": "blocked",
                "reason": "privacy_policy_cloud_blocked",
                "success": False,
            }

    # Diagnostic logging (Step 8)
    logger.info(
        f"[AI_GATEWAY] REQUEST_START source={req_source} request_id={latency_request_id} "
        f"trigger={req_trigger} session_id={req_session_id} "
        f"user_initiated={str(req_user_initiated).lower()} background={str(is_bg).lower()} "
        f"reason=\"{req_reason}\""
    )

    # Hard Safety Boundary (Step 7): Disallow inference during startup restoration
    if req_trigger == "STARTUP_RESTORE":
        logger.warning(
            f"[AI_GATEWAY] Blocked LLM inference during STARTUP_RESTORE: "
            f"conversation restoration must not trigger inference. (request_id={latency_request_id})"
        )
        return {
            "text": "",
            "content": "",
            "status": "blocked",
            "reason": "blocked_during_startup_restore"
        }

    cancellation_token = kwargs.get("cancellation_token")
    if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
        logger.info(f"[AI_GATEWAY] Early cancellation before execution: {cancellation_token.cancellation_reason}")
        return {
            "text": "",
            "content": "",
            "status": "cancelled",
            "reason": cancellation_token.cancellation_reason or "cancellation_requested",
            "cancelled": True,
        }

    for i, p_name in enumerate(fallback_queue):
        if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
            logger.info(f"[AI_GATEWAY] Cancellation observed before attempt {p_name}: {cancellation_token.cancellation_reason}")
            return {
                "text": "",
                "content": "",
                "status": "cancelled",
                "reason": cancellation_token.cancellation_reason or "cancellation_requested",
                "cancelled": True,
            }

        t_attempt_start = time.time()
        target_model = model or "default"
        logger.info(f"[AI_GATEWAY] PROVIDER_ATTEMPT provider={p_name.upper()} model={target_model}")
        try:
            from core.latency_instrumentation import mark, mark_unavailable
            mark(latency_request_id, "MODEL_REQUEST_START")
            active_provider = get_provider(p_name)
            chat_kwargs = dict(kwargs)
            chat_kwargs.pop("cancellation_token", None)
            on_segment = chat_kwargs.pop("on_segment", None)
            if cancellation_token is not None and (
                p_name in ("local_conversation", "qwen3_conversation", "openrouter")
                or callable(on_segment)
            ):
                chat_kwargs["cancellation_token"] = cancellation_token

            segment_buf = []
            segments_emitted = 0
            raw_chunks_seen = 0

            def _emit_ready_segments(chunk_text: str) -> None:
                nonlocal segments_emitted, raw_chunks_seen
                if not chunk_text:
                    return
                raw_chunks_seen += 1
                if not callable(on_segment):
                    return
                if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
                    return
                segment_buf.append(chunk_text)
                joined = "".join(segment_buf)
                # Split on sentence end (. ! ? newline) when reasonably sized (>= 20 chars)
                while True:
                    idx = -1
                    for sep in ("\n", ". ", "! ", "? "):
                        pos = joined.find(sep)
                        if pos != -1 and (idx == -1 or pos < idx):
                            idx = pos + len(sep)
                    if idx != -1 and idx >= 20:
                        sentence = joined[:idx].strip()
                        joined = joined[idx:].lstrip()
                        if sentence:
                            segments_emitted += 1
                            on_segment(sentence)
                    else:
                        break
                segment_buf.clear()
                if joined:
                    segment_buf.append(joined)

            if callable(on_segment):
                chat_kwargs["on_text_chunk"] = _emit_ready_segments

            stream_mode = chat_kwargs.pop("stream", True)
            res = active_provider.chat(
                prompt=prompt,
                system_instruction=system_instruction,
                temperature=temperature,
                model=model,
                latency_request_id=latency_request_id,
                stream=stream_mode,
                **chat_kwargs
            )
            if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
                logger.info(f"[AI_GATEWAY] Cancellation observed after attempt {p_name}")
                return {
                    "text": "",
                    "content": "",
                    "status": "cancelled",
                    "reason": cancellation_token.cancellation_reason or "cancellation_requested",
                    "cancelled": True,
                }
            # Flush trailing partial buffer for streaming or emit fallback complete text if provider didn't stream
            if callable(on_segment) and not (cancellation_token and getattr(cancellation_token, "is_cancelled", False)):
                remainder = "".join(segment_buf).strip()
                if remainder:
                    segments_emitted += 1
                    on_segment(remainder)
                elif segments_emitted == 0 and res.get("text"):
                    full_txt = str(res.get("text") or "").strip()
                    if full_txt:
                        segments_emitted += 1
                        on_segment(full_txt)
            res["segments_emitted"] = segments_emitted
            was_streamed = bool(res.get("streamed", False) or raw_chunks_seen > 0)
            res["streamed"] = was_streamed
            if not stream_mode or not was_streamed:
                reason_tag = "stream_disabled" if not stream_mode else "provider_chat_is_non_streaming"
                mark_unavailable(latency_request_id, "MODEL_FIRST_TOKEN", reason_tag)
            latency = time.time() - start_time
            latency_ms = (time.time() - t_attempt_start) * 1000.0
            mark(latency_request_id, "MODEL_COMPLETE")
            usage = res.get("usage", {})
            resp_model = res.get("model", target_model)

            logger.info(
                f"[AI_GATEWAY] PROVIDER_SUCCESS provider={p_name.upper()} model={resp_model} latency_ms={latency_ms:.1f}"
            )
            res.update({
                "provider": p_name,
                "model": resp_model,
                "latency": latency,
                "latency_ms": latency_ms,
                "success": True,
                "error_type": None,
                "http_status": 200,
                "retryable": False,
            })
            return res
        except Exception as exc:
            last_exc = exc
            err_type, http_status = classify_provider_error(exc)
            sanitized_err = _sanitize_error_msg(str(exc))
            logger.warning(
                f"[AI_GATEWAY] PROVIDER_FAILURE provider={p_name.upper()} status={http_status} error={err_type}"
            )
            if p_name in ("local_conversation", "qwen3_conversation"):
                from events.state import emit_event
                next_p = fallback_queue[i + 1] if i + 1 < len(fallback_queue) else "NONE"
                emit_event("LOCAL_CONVERSATION_FALLBACK", {
                    "from_provider": p_name,
                    "to_provider": next_p,
                    "reason": sanitized_err,
                })

            # Set cooldown for future requests (does not block immediate failover for current request)
            if err_type in ("RATE_LIMIT", "BILLING_402"):
                set_provider_cooldown(p_name, 60.0, reason=f"{err_type}: {sanitized_err}")
            elif err_type in ("TIMEOUT", "GATEWAY_TIMEOUT"):
                set_provider_cooldown(p_name, 15.0, reason="Timeout")
            elif err_type in ("AUTH_FAILURE", "FORBIDDEN", "MODEL_NOT_FOUND", "SERVER_ERROR", "BAD_GATEWAY", "UNAVAILABLE", "ENDPOINT_UNAVAILABLE", "NETWORK_FAILURE"):
                set_provider_cooldown(p_name, 30.0, reason=f"{err_type}: {sanitized_err}")

            next_provider = fallback_queue[i + 1] if i + 1 < len(fallback_queue) else None
            if next_provider:
                logger.info(f"[AI_GATEWAY] PROVIDER_FAILOVER from={p_name.upper()} to={next_provider.upper()}")
            else:
                logger.error(f"[AI Gateway] {p_name.upper()} inference failed ({err_type}): {sanitized_err}")

    latency = time.time() - start_time
    sanitized_last_exc = _sanitize_error_msg(str(last_exc))
    logger.error(
        f"[AI Gateway] All chat fallbacks failed | Latency: {latency:.4f}s | "
        f"Error: {sanitized_last_exc}"
    )
    raise last_exc

def generate_vision(
    prompt: str,
    image_data: Any,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    policy: Optional[Union[RoutingPolicy, str]] = None,
    **kwargs
) -> Dict[str, Any]:
    """
    Entry point for all image/vision analysis requests.
    Defaults to LOCAL_VISION_AGENT policy: Local Qwen2.5-VL -> Gemini -> OpenRouter.
    """
    if policy is None:
        policy = RoutingPolicy.LOCAL_VISION_AGENT

    fallback_queue = _get_fallback_queue(requested_provider=provider, policy=policy)
    start_time = time.time()
    last_exc = None

    from core.request_context import get_request_id, get_request_metadata, is_foreground, generate_request_id
    latency_request_id = kwargs.get("request_id") or get_request_id() or generate_request_id("req" if is_foreground() else "bg")
    is_bg = not is_foreground()
    meta = get_request_metadata()

    req_source = kwargs.get("source") or meta.get("source") or ("BACKGROUND" if is_bg else "VOICE")
    req_trigger = kwargs.get("trigger") or meta.get("trigger") or ("VISION_INSPECTION" if is_bg else "USER_COMMAND")
    req_user_initiated = kwargs.get("user_initiated") if kwargs.get("user_initiated") is not None else (
        meta.get("user_initiated") if meta.get("user_initiated") is not None else (not is_bg)
    )
    req_session_id = kwargs.get("session_id") or meta.get("session_id") or ""
    req_reason = kwargs.get("reason") or meta.get("reason") or ""

    logger.info(
        f"[AI_GATEWAY] REQUEST_START source={req_source} request_id={latency_request_id} "
        f"trigger={req_trigger} session_id={req_session_id} "
        f"user_initiated={str(req_user_initiated).lower()} background={str(is_bg).lower()} "
        f"reason=\"{req_reason}\""
    )

    if req_trigger == "STARTUP_RESTORE":
        logger.warning(
            f"[AI_GATEWAY] Blocked vision inference during STARTUP_RESTORE (request_id={latency_request_id})"
        )
        return {
            "text": "",
            "content": "",
            "status": "blocked",
            "reason": "blocked_during_startup_restore"
        }

    cancellation_token = kwargs.get("cancellation_token")
    if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
        return {
            "text": "",
            "content": "",
            "status": "cancelled",
            "reason": cancellation_token.cancellation_reason or "cancellation_requested",
            "cancelled": True,
        }

    image_sensitivity = str(kwargs.pop("image_sensitivity", meta.get("image_sensitivity", "")) or "").strip().lower()
    sensitivity_unknown_or_restricted = image_sensitivity in ("unknown", "confidential", "private", "restricted", "secret")
    privacy_sensitive = bool(kwargs.pop("privacy_sensitive", False)) or sensitivity_unknown_or_restricted
    allow_cloud_fallback = bool(kwargs.pop("allow_cloud_fallback", True))
    has_secret_payload = _contains_secret_or_credential(prompt)
    has_sensitive_payload = has_secret_payload or _is_private_or_secret_payload(prompt)
    mixed_priv_meta = bool(meta.get("privacy_sensitive") or meta.get("mixed_provenance_private"))
    if has_secret_payload or privacy_sensitive or (has_sensitive_payload and (is_bg or mixed_priv_meta)):
        privacy_sensitive = True
        allow_cloud_fallback = False

    if privacy_sensitive or not allow_cloud_fallback:
        local_vision_providers = ("local_2", "local_1", "local", "ollama")
        fallback_queue = [p for p in fallback_queue if p in local_vision_providers]
        if not fallback_queue:
            logger.warning(f"[AI_GATEWAY] Blocked cloud vision egress due to privacy/offline policy (request_id={latency_request_id}).")
            return {
                "text": "",
                "content": "",
                "status": "blocked",
                "reason": "privacy_policy_cloud_blocked",
                "success": False,
            }

    for i, p_name in enumerate(fallback_queue):
        if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
            return {
                "text": "",
                "content": "",
                "status": "cancelled",
                "reason": cancellation_token.cancellation_reason or "cancellation_requested",
                "cancelled": True,
            }
        t_attempt_start = time.time()
        target_model = model or "default"
        logger.info(f"[AI_GATEWAY] PROVIDER_ATTEMPT provider={p_name.upper()} model={target_model}")
        try:
            active_provider = get_provider(p_name)
            res = active_provider.vision(
                prompt=prompt,
                image_data=image_data,
                model=model,
                **kwargs
            )
            if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
                logger.info(f"[AI_GATEWAY] Discarding vision response after cancellation on {p_name}")
                return {
                    "text": "",
                    "content": "",
                    "status": "cancelled",
                    "reason": cancellation_token.cancellation_reason or "cancellation_requested",
                    "cancelled": True,
                }
            latency = time.time() - start_time
            latency_ms = (time.time() - t_attempt_start) * 1000.0
            usage = res.get("usage", {})
            resp_model = res.get("model", target_model)

            logger.info(
                f"[AI_GATEWAY] PROVIDER_SUCCESS provider={p_name.upper()} model={resp_model} latency_ms={latency_ms:.1f}"
            )
            res.update({
                "provider": p_name,
                "model": resp_model,
                "latency": latency,
                "latency_ms": latency_ms,
                "success": True,
                "error_type": None,
                "http_status": 200,
                "retryable": False,
            })
            return res
        except Exception as exc:
            last_exc = exc
            err_type, http_status = classify_provider_error(exc)
            sanitized_err = _sanitize_error_msg(str(exc))
            logger.warning(
                f"[AI_GATEWAY] PROVIDER_FAILURE provider={p_name.upper()} status={http_status} error={err_type}"
            )

            if err_type in ("RATE_LIMIT", "BILLING_402"):
                set_provider_cooldown(p_name, 60.0, reason=f"{err_type}: {sanitized_err}")
            elif err_type in ("TIMEOUT", "GATEWAY_TIMEOUT"):
                set_provider_cooldown(p_name, 15.0, reason="Timeout")
            elif err_type in ("AUTH_FAILURE", "FORBIDDEN", "MODEL_NOT_FOUND", "SERVER_ERROR", "BAD_GATEWAY", "UNAVAILABLE", "ENDPOINT_UNAVAILABLE", "NETWORK_FAILURE"):
                set_provider_cooldown(p_name, 30.0, reason=f"{err_type}: {sanitized_err}")

            next_provider = fallback_queue[i + 1] if i + 1 < len(fallback_queue) else None
            if next_provider:
                logger.info(f"[AI_GATEWAY] PROVIDER_FAILOVER from={p_name.upper()} to={next_provider.upper()}")
            else:
                logger.error(f"[AI Gateway] {p_name.upper()} vision inference failed ({err_type}): {sanitized_err}")

    latency = time.time() - start_time
    sanitized_last_exc = _sanitize_error_msg(str(last_exc))
    logger.error(
        f"[AI Gateway] All vision fallbacks failed | Latency: {latency:.4f}s | "
        f"Error: {sanitized_last_exc}"
    )
    raise last_exc

def generate_embeddings(
    text: str,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    policy: Optional[Union[RoutingPolicy, str]] = None,
    **kwargs
) -> Dict[str, Any]:
    """
    Entry point for all embeddings requests.
    Falls back in order: Gemini -> OpenAI -> OpenRouter -> Lightweight fallback.
    Never cascades to LocalProvider.
    """
    if policy is None:
        policy = RoutingPolicy.EMBEDDING

    privacy_sensitive = bool(kwargs.pop("privacy_sensitive", False))
    if privacy_sensitive or _is_private_or_secret_payload(text):
        logger.info("[AI_GATEWAY] Blocked cloud embedding egress for private/sensitive payload; returning local fallback vector.")
        return {
            "embedding": [0.0] * 384,
            "provider": "privacy_local_fallback",
            "latency": 0.0,
            "model": "local-fallback-384",
            "privacy_blocked": True,
        }

    fallback_queue = _get_fallback_queue(requested_provider=provider, policy=policy)
    start_time = time.time()
    last_exc = None

    for p_name in fallback_queue:
        try:
            active_provider = get_provider(p_name)
            res = active_provider.embeddings(
                text=text,
                model=model,
                **kwargs
            )
            latency = time.time() - start_time
            usage = res.get("usage", {})
            resp_model = res.get("model", "unknown")

            logger.info(
                f"[AI Gateway] Provider={p_name.upper()} | Model={resp_model} | Latency={latency:.4f}s"
            )
            res["provider"] = p_name
            res["latency"] = latency
            return res
        except Exception as exc:
            last_exc = exc
            err_type = _classify_error(exc)
            sanitized_err = _sanitize_error_msg(str(exc))
            if err_type == "billing_402":
                set_provider_cooldown(p_name, 60.0, reason=f"402 Payment Required: {sanitized_err}")
            logger.warning(
                f"[AI Gateway] Embeddings failed for provider '{p_name}' ({err_type}): {sanitized_err}. Trying next fallback..."
            )

    latency = time.time() - start_time
    logger.warning(
        f"[AI Gateway] All embeddings fallbacks failed | Latency: {latency:.4f}s | "
        f"Returning lightweight fallback embedding."
    )
    return {
        "embedding": [0.0] * 384,
        "provider": "fallback",
        "latency": latency,
        "model": "local-fallback-384"
    }

def health_check() -> Dict[str, bool]:
    """
    Runs health check across supported providers.
    In CLOUD mode, skips local model probe entirely (never queries 127.0.0.1:8000).
    """
    results = {}
    from config.settings import get_llm_mode, get_model_profile
    llm_mode = get_llm_mode()
    profile = get_model_profile()
    skip_local_probe = (
        profile == "CLOUD_ONLY"
        or (llm_mode == "CLOUD" and profile in ("LEGACY", "CLOUD_ONLY"))
    )

    if not skip_local_probe:
        try:
            p_local = get_provider("local")
            is_healthy = bool(p_local.health())
            results["local"] = is_healthy
            results["fast_local"] = is_healthy
            results["heavy_local"] = is_healthy
        except Exception as e:
            logger.debug(f"[AI Gateway] Local model health check probe: {e}")
            results["fast_local"] = False
            results["heavy_local"] = False
            results["local"] = False
    else:
        results["local"] = False
        results["fast_local"] = False
        results["heavy_local"] = False

    for name in ["openrouter", "gemini", "xai"]:
        try:
            p = get_provider(name)
            results[name] = bool(p.health())
        except Exception as e:
            logger.debug(f"[AI Gateway] Health check probe failed for provider {name}: {e}")
            results[name] = False
    return results


def get_provider_status(provider_name: str) -> Dict[str, Any]:
    """
    Returns explicit availability status and metadata for a provider without exposing secrets.
    """
    p_name = provider_name.lower().strip()
    from providers.llm.adapters import ProviderStatus

    if not is_provider_available(p_name):
        return {
            "provider": p_name,
            "status": ProviderStatus.DEGRADED.value,
            "reason": "Currently in cooldown",
        }

    try:
        p = get_provider(p_name)
        if hasattr(p, "get_status"):
            st = p.get_status()
            return {"provider": p_name, "status": st.value if hasattr(st, "value") else str(st)}
        elif p.health():
            return {"provider": p_name, "status": ProviderStatus.AVAILABLE.value}
        else:
            return {"provider": p_name, "status": ProviderStatus.UNAVAILABLE.value}
    except Exception as exc:
        return {"provider": p_name, "status": ProviderStatus.UNAVAILABLE.value, "error": str(exc)}


def query_multiple_sync(
    providers: List[str],
    prompt: str,
    system_instruction: Optional[str] = None,
    temperature: float = 0.1,
    **kwargs
) -> List[Dict[str, Any]]:
    """
    Queries multiple providers concurrently using thread pool and returns all responses.
    Allows side-by-side comparison across OpenRouter, Gemini, and Local endpoints.
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from providers.llm.adapters import LLMResponse

    results: List[Dict[str, Any]] = []

    def _query_single(p_name: str) -> Dict[str, Any]:
        t_start = time.time()
        try:
            active_provider = get_provider(p_name)
            res = active_provider.chat(
                prompt=prompt,
                system_instruction=system_instruction,
                temperature=temperature,
                **kwargs
            )
            dur_ms = (time.time() - t_start) * 1000.0
            return {
                "provider": p_name,
                "model": res.get("model", "unknown"),
                "text": res.get("text", ""),
                "latency_ms": dur_ms,
                "success": True,
                "error": None,
                "usage": res.get("usage", {}),
            }
        except Exception as exc:
            dur_ms = (time.time() - t_start) * 1000.0
            return {
                "provider": p_name,
                "model": "unknown",
                "text": "",
                "latency_ms": dur_ms,
                "success": False,
                "error": str(exc),
                "usage": {},
            }

    with ThreadPoolExecutor(max_workers=max(1, len(providers)), thread_name_prefix="gateway_multi") as pool:
        futures = {pool.submit(_query_single, p): p for p in providers}
        for future in as_completed(futures):
            try:
                results.append(future.result())
            except Exception as exc:
                p_err = futures[future]
                results.append({
                    "provider": p_err,
                    "model": "unknown",
                    "text": "",
                    "latency_ms": 0.0,
                    "success": False,
                    "error": str(exc),
                    "usage": {},
                })

    return results


async def query_multiple(
    providers: List[str],
    prompt: str,
    system_instruction: Optional[str] = None,
    temperature: float = 0.1,
    **kwargs
) -> List[Dict[str, Any]]:
    """
    Asynchronous version of query_multiple executing concurrent provider requests.
    """
    import asyncio
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(
        None,
        query_multiple_sync,
        providers,
        prompt,
        system_instruction,
        temperature,
        *kwargs.values()
    )



