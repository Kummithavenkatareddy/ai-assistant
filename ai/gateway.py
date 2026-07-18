import os
import time
from typing import Optional, Dict, Any, List
from logs.logger import logger
from ai.providers.factory import get_provider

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
    Uses provider specified in provider override or AI_PROVIDER env var.
    Falls back to Gemini/OpenAI if primary provider fails.
    """
    active_provider_name = provider or os.getenv("AI_PROVIDER", "gemini")
    active_provider_name = active_provider_name.lower().strip()
    if active_provider_name == "openrouter":
        active_provider_name = "gemini"
    
    start_time = time.time()
    last_exc = None
    
    # Establish fallback order
    fallback_queue = [active_provider_name]
    if "gemini" not in fallback_queue and os.getenv("GEMINI_API_KEY"):
        fallback_queue.append("gemini")
    if "openai" not in fallback_queue and os.getenv("OPENAI_API_KEY"):
        fallback_queue.append("openai")
    if "openrouter" in fallback_queue:
        fallback_queue.remove("openrouter")
        
    for p_name in fallback_queue:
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
                f"[AI Gateway] chat request succeeded | "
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
            logger.warning(
                f"[AI Gateway] Chat request failed for provider '{p_name}'. "
                f"Error: {exc}. Trying next fallback..."
            )
            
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
    Falls back to Gemini/OpenAI if primary provider fails.
    """
    active_provider_name = provider or os.getenv("AI_PROVIDER", "gemini")
    active_provider_name = active_provider_name.lower().strip()
    if active_provider_name == "openrouter":
        active_provider_name = "gemini"
    
    start_time = time.time()
    last_exc = None
    
    fallback_queue = [active_provider_name]
    if "gemini" not in fallback_queue and os.getenv("GEMINI_API_KEY"):
        fallback_queue.append("gemini")
    if "openai" not in fallback_queue and os.getenv("OPENAI_API_KEY"):
        fallback_queue.append("openai")
    if "openrouter" in fallback_queue:
        fallback_queue.remove("openrouter")
        
    for p_name in fallback_queue:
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
                f"[AI Gateway] vision request succeeded | "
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
            logger.warning(
                f"[AI Gateway] Vision request failed for provider '{p_name}'. "
                f"Error: {exc}. Trying next fallback..."
            )
            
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
    Falls back to Gemini/OpenAI if primary provider fails.
    """
    active_provider_name = provider or os.getenv("AI_PROVIDER", "gemini")
    active_provider_name = active_provider_name.lower().strip()
    if active_provider_name == "openrouter":
        active_provider_name = "gemini"
    
    start_time = time.time()
    last_exc = None
    
    fallback_queue = [active_provider_name]
    if "gemini" not in fallback_queue and os.getenv("GEMINI_API_KEY"):
        fallback_queue.append("gemini")
    if "openai" not in fallback_queue and os.getenv("OPENAI_API_KEY"):
        fallback_queue.append("openai")
    if "openrouter" in fallback_queue:
        fallback_queue.remove("openrouter")
        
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
            logger.warning(
                f"[AI Gateway] Embeddings request failed for provider '{p_name}'. "
                f"Error: {exc}. Trying next fallback..."
            )
            
    latency = time.time() - start_time
    logger.error(
        f"[AI Gateway] All embeddings fallbacks failed | Latency: {latency:.4f}s | "
        f"Error: {last_exc}"
    )
    raise last_exc

def health_check() -> Dict[str, bool]:
    """
    Runs health check across all supported providers.
    """
    results = {}
    for name in ["gemini", "ollama", "openrouter"]:
        try:
            p = get_provider(name)
            results[name] = p.health()
        except Exception as e:
            logger.warning(f"[AI Gateway] Health check failed for provider {name}: {e}")
            results[name] = False
    return results
