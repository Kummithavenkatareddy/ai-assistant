import os
import time
from enum import Enum
from typing import Optional, Dict, Any, List, Union
from logs.logger import logger
from providers.llm.factory import get_provider

class RoutingPolicy(str, Enum):
    CLOUD_AGENT = "cloud_agent"
    LOCAL_VISION_AGENT = "local_vision_agent"
    EMBEDDING = "embedding"
    FAST_LOCAL = "fast_local"
    HEAVY_LOCAL = "heavy_local"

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
    for key_env in ("OPENROUTER_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY"):
        val = os.getenv(key_env, "").strip("'\" \t\r\n")
        if val and len(val) > 6:
            msg = msg.replace(val, f"{val[:3]}...{val[-3:]}")
    return msg

def _classify_error(exc: Exception) -> str:
    err_str = str(exc).lower()
    if "402" in err_str or "payment required" in err_str or "insufficient_credits" in err_str:
        return "billing_402"
    if "429" in err_str or "rate limit" in err_str or "quota exceeded" in err_str or "resource_exhausted" in err_str:
        return "rate_limit_429"
    if "401" in err_str or "unauthorized" in err_str or "invalid api key" in err_str or "permission_denied" in err_str:
        return "auth_401"
    if "timeout" in err_str or "timed out" in err_str or "deadline_exceeded" in err_str:
        return "timeout"
    return "general_error"

def _get_fallback_queue(
    requested_provider: Optional[str] = None,
    policy: Optional[Union[RoutingPolicy, str]] = None,
) -> List[str]:
    """
    Constructs provider fallback queue according to routing policy:
    - CLOUD_AGENT: ['openrouter', 'gemini']. Strictly excludes 'local'.
    - LOCAL_VISION_AGENT: ['local', 'gemini', 'openrouter'].
    - EMBEDDING: ['gemini', 'openai', 'openrouter']. Strictly excludes 'local'.
    """
    if isinstance(policy, str):
        try:
            policy = RoutingPolicy(policy.lower().strip())
        except ValueError:
            policy = None

    req = requested_provider.lower().strip() if requested_provider else None

    if policy == RoutingPolicy.CLOUD_AGENT:
        if req == "gemini":
            base_order = ["gemini", "openrouter", "openai"]
        elif req == "openai":
            base_order = ["openai", "openrouter", "gemini"]
        else:
            base_order = ["openrouter", "gemini", "openai"]
    elif policy in (RoutingPolicy.FAST_LOCAL, RoutingPolicy.HEAVY_LOCAL):
        if req == "gemini":
            base_order = ["gemini", "local_1", "openrouter", "local_2"]
        elif req == "openrouter":
            base_order = ["openrouter", "local_1", "gemini", "local_2"]
        else:
            base_order = ["local_1", "local_2", "openrouter", "gemini"]
    elif policy == RoutingPolicy.LOCAL_VISION_AGENT:
        if req == "gemini":
            base_order = ["gemini", "local_1", "openrouter", "local_2"]
        elif req == "openrouter":
            base_order = ["openrouter", "gemini", "local_1", "local_2"]
        else:
            base_order = ["local_1", "local_2", "gemini", "openrouter"]
    elif policy == RoutingPolicy.EMBEDDING:
        if req == "openai":
            base_order = ["openai", "gemini", "openrouter"]
        elif req == "openrouter":
            base_order = ["openrouter", "gemini", "openai"]
        else:
            base_order = ["gemini", "openai", "openrouter"]
    else:
        # Fallback for unspecified policy: canonical 5-provider fallback order
        try:
            from config.settings import get_llm_fallback_order
            configured_order = get_llm_fallback_order()
        except Exception:
            configured_order = ["openrouter", "gemini", "openai", "local_1", "local_2"]
        base_order = list(configured_order)
        if req and req in base_order:
            base_order.remove(req)
            base_order.insert(0, req)
        elif req:
            base_order.insert(0, req)

    # Filter according to API key presence
    candidate_queue: List[str] = []
    for p in base_order:
        if req and p == req:
            candidate_queue.append(p)
            continue
        if p == "openrouter" and not os.getenv("OPENROUTER_API_KEY"):
            continue
        if p == "gemini" and not os.getenv("GEMINI_API_KEY"):
            continue
        if p == "openai" and not os.getenv("OPENAI_API_KEY"):
            continue
        candidate_queue.append(p)

    # Filter out cooled-down providers
    available_queue = [p for p in candidate_queue if is_provider_available(p)]
    if available_queue:
        return available_queue

    # If all candidates are currently in cooldown, attempt candidate_queue anyway
    return candidate_queue or (["local_1"] if policy == RoutingPolicy.LOCAL_VISION_AGENT else ["openrouter"])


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
        env_provider = os.getenv("AI_PROVIDER", "").lower().strip()
        if (provider and provider.lower().strip() in ("local", "offline", "ollama")) or env_provider in ("local", "offline", "ollama"):
            policy = RoutingPolicy.LOCAL_VISION_AGENT
        else:
            policy = RoutingPolicy.CLOUD_AGENT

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

    for i, p_name in enumerate(fallback_queue):
        try:
            from core.latency_instrumentation import mark, mark_unavailable
            mark(latency_request_id, "MODEL_REQUEST_START")
            active_provider = get_provider(p_name)
            res = active_provider.chat(
                prompt=prompt,
                system_instruction=system_instruction,
                temperature=temperature,
                model=model,
                latency_request_id=latency_request_id,
                stream=kwargs.get("stream", True),
                **kwargs
            )
            if not res.get("streamed", False):
                mark_unavailable(latency_request_id, "MODEL_FIRST_TOKEN", "provider_chat_is_non_streaming")
            latency = time.time() - start_time
            mark(latency_request_id, "MODEL_COMPLETE")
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
            elif err_type == "rate_limit_429":
                set_provider_cooldown(p_name, 60.0, reason=f"429 Rate Limit: {sanitized_err}")
                logger.warning(f"[{p_name.upper()}_COOLDOWN] Entered 60.0s cooldown due to HTTP 429. Skipping {p_name.upper()}.")
            elif err_type == "timeout":
                set_provider_cooldown(p_name, 15.0, reason="Timeout")

            next_provider = fallback_queue[i + 1] if i + 1 < len(fallback_queue) else None
            if next_provider:
                logger.warning(f"[AI Gateway] {p_name.upper()} inference failed ({err_type}): {sanitized_err}")
                logger.warning(f"[AI Gateway] Falling back to {next_provider.upper()}")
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

    for i, p_name in enumerate(fallback_queue):
        try:
            active_provider = get_provider(p_name)
            res = active_provider.vision(
                prompt=prompt,
                image_data=image_data,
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
            elif err_type == "rate_limit_429":
                set_provider_cooldown(p_name, 60.0, reason=f"429 Rate Limit: {sanitized_err}")
                logger.warning(f"[{p_name.upper()}_COOLDOWN] Entered 60.0s cooldown due to HTTP 429. Skipping {p_name.upper()}.")
            elif err_type == "timeout":
                set_provider_cooldown(p_name, 15.0, reason="Timeout")

            next_provider = fallback_queue[i + 1] if i + 1 < len(fallback_queue) else None
            if next_provider:
                logger.warning(f"[AI Gateway] {p_name.upper()} vision inference failed ({err_type}): {sanitized_err}")
                logger.warning(f"[AI Gateway] Falling back to {next_provider.upper()}")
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
    Runs health check across all supported providers:
    fast_local, heavy_local, local, openrouter, gemini.
    Probes external endpoints without in-process model loading.
    """
    results = {}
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

    for name in ["openrouter", "gemini"]:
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



