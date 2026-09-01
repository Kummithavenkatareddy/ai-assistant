import os
import time
from typing import Optional, Dict, Any, List
from logs.logger import logger
from ai.providers.factory import get_provider

_disabled_providers: set = set()

def disable_provider(provider_name: str, reason: str = "") -> None:
    """Disables a provider for the remainder of the session (e.g. 402 Payment Required)."""
    p = provider_name.lower().strip()
    if p not in _disabled_providers:
        _disabled_providers.add(p)
        logger.warning(f"[AI Gateway] Disabling provider '{p}' for session. Reason: {reason}")

def _get_fallback_queue(requested_provider: Optional[str] = None) -> List[str]:
    """
    Constructs provider fallback queue according to required priority:
    1. Local Qwen2.5-VL-7B-int4
    2. Gemini
    3. OpenRouter
    4. Structured failure
    """
    primary = (requested_provider or os.getenv("AI_PROVIDER", "local")).lower().strip()
    if primary in ("offline", "ollama"):
        primary = "local"

    default_order = ["local", "gemini", "openrouter"]

    if primary in ("gemini", "openrouter", "local"):
        if primary in default_order:
            default_order.remove(primary)
        default_order.insert(0, primary)

    queue = []
    for p in default_order:
        if p in _disabled_providers:
            continue
        if requested_provider and p == requested_provider.lower().strip():
            queue.append(p)
            continue
        if p == "openrouter" and not os.getenv("OPENROUTER_API_KEY"):
            continue
        if p == "gemini" and not os.getenv("GEMINI_API_KEY"):
            continue
        queue.append(p)

    return queue or ["local"]



def generate_chat(
    prompt: str,
    system_instruction: Optional[str] = None,
    temperature: float = 0.1,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    **kwargs
) -> Dict[str, Any]:
    """
    Entry point for all text generation/chat requests.
    Falls back in order: local -> gemini -> openrouter.
    """
    fallback_queue = _get_fallback_queue(provider)
    start_time = time.time()
    last_exc = None

    for i, p_name in enumerate(fallback_queue):
        try:
            active_provider = get_provider(p_name)
            res = active_provider.chat(
                prompt=prompt,
                system_instruction=system_instruction,
                temperature=temperature,
                model=model,
                **kwargs
            )
            latency = time.time() - start_time
            usage = res.get("usage", {})
            resp_model = res.get("model", "unknown")

            logger.info(
                f"[AI] Provider={p_name.upper()} | Model={resp_model} | Latency={latency:.4f}s"
            )
            res["provider"] = p_name
            res["latency"] = latency
            return res
        except Exception as exc:
            last_exc = exc
            err_str = str(exc).lower()
            if "402" in err_str or "payment required" in err_str or "insufficient_credits" in err_str:
                disable_provider(p_name, reason=str(exc))
            
            next_provider = fallback_queue[i + 1] if i + 1 < len(fallback_queue) else None
            if next_provider:
                logger.warning(f"[AI] {p_name.capitalize()} inference failed: {exc}")
                logger.warning(f"[AI] Falling back to {next_provider.capitalize()}")
            else:
                logger.error(f"[AI] {p_name.capitalize()} inference failed: {exc}")

    latency = time.time() - start_time
    logger.error(
        f"[AI Gateway] All chat fallbacks failed | Latency: {latency:.4f}s | "
        f"Error: {last_exc}"
    )
    raise last_exc

def generate_vision(
    prompt: str,
    image_data: Any,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    **kwargs
) -> Dict[str, Any]:
    """
    Entry point for all image/vision analysis requests.
    Falls back in order: local -> gemini -> openrouter.
    """
    fallback_queue = _get_fallback_queue(provider)
    start_time = time.time()
    last_exc = None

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
                f"[AI] Provider={p_name.upper()} | Model={resp_model} | Latency={latency:.4f}s"
            )
            res["provider"] = p_name
            res["latency"] = latency
            return res
        except Exception as exc:
            last_exc = exc
            err_str = str(exc).lower()
            if "402" in err_str or "payment required" in err_str or "insufficient_credits" in err_str:
                disable_provider(p_name, reason=str(exc))

            next_provider = fallback_queue[i + 1] if i + 1 < len(fallback_queue) else None
            if next_provider:
                logger.warning(f"[AI] {p_name.capitalize()} vision inference failed: {exc}")
                logger.warning(f"[AI] Falling back to {next_provider.capitalize()}")
            else:
                logger.error(f"[AI] {p_name.capitalize()} vision inference failed: {exc}")

    latency = time.time() - start_time
    logger.error(
        f"[AI Gateway] All vision fallbacks failed | Latency: {latency:.4f}s | "
        f"Error: {last_exc}"
    )
    raise last_exc

def generate_embeddings(
    text: str,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    **kwargs
) -> Dict[str, Any]:
    """
    Entry point for all embeddings requests.
    Falls back in order: local -> gemini -> openai.
    """
    fallback_queue = _get_fallback_queue(provider)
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
                f"[AI Gateway] embeddings request succeeded | "
                f"Provider: {p_name} | "
                f"Model: {resp_model} | "
                f"Latency: {latency:.4f}s | "
                f"Usage: {usage}"
            )
            res["provider"] = p_name
            res["latency"] = latency
            return res
        except Exception as exc:
            last_exc = exc
            err_str = str(exc).lower()
            if "402" in err_str or "payment required" in err_str or "insufficient_credits" in err_str:
                disable_provider(p_name, reason=str(exc))
            logger.warning(
                f"[AI Gateway] Embeddings request failed for provider '{p_name}'. "
                f"Error: {exc}. Trying next fallback..."
            )

    latency = time.time() - start_time
    logger.warning(
        f"[AI Gateway] All embeddings fallbacks failed | Latency: {latency:.4f}s | "
        f"Error: {last_exc}. Returning lightweight fallback embedding."
    )
    return {
        "embedding": [0.0] * 384,
        "provider": "fallback",
        "latency": latency,
        "model": "local-fallback-384"
    }



def health_check() -> Dict[str, bool]:
    """
    Runs health check across all supported providers.
    """
    results = {}
    for name in ["local", "openrouter", "gemini"]:
        try:
            p = get_provider(name)
            results[name] = p.health()
        except Exception as e:
            logger.warning(f"[AI Gateway] Health check failed for provider {name}: {e}")
            results[name] = False
    return results

