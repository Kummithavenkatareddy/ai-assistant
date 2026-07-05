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
    """
    active_provider_name = provider or os.getenv("AI_PROVIDER", "gemini")
    active_provider = get_provider(active_provider_name)
    
    start_time = time.time()
    try:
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
            f"Provider: {active_provider_name} | "
            f"Model: {resp_model} | "
            f"Latency: {latency:.4f}s | "
            f"Usage: {usage}"
        )
        
        res["provider"] = active_provider_name
        res["latency"] = latency
        return res
    except Exception as exc:
        latency = time.time() - start_time
        logger.error(
            f"[AI Gateway] chat request failed | "
            f"Provider: {active_provider_name} | "
            f"Latency: {latency:.4f}s | "
            f"Error: {exc}"
        )
        raise exc

def generate_vision(
    prompt: str,
    image_data: Any,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    **kwargs
) -> Dict[str, Any]:
    """
    Entry point for all image/vision analysis requests.
    """
    active_provider_name = provider or os.getenv("AI_PROVIDER", "gemini")
    active_provider = get_provider(active_provider_name)
    
    start_time = time.time()
    try:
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
            f"Provider: {active_provider_name} | "
            f"Model: {resp_model} | "
            f"Latency: {latency:.4f}s | "
            f"Usage: {usage}"
        )
        
        res["provider"] = active_provider_name
        res["latency"] = latency
        return res
    except Exception as exc:
        latency = time.time() - start_time
        logger.error(
            f"[AI Gateway] vision request failed | "
            f"Provider: {active_provider_name} | "
            f"Latency: {latency:.4f}s | "
            f"Error: {exc}"
        )
        raise exc

def generate_embeddings(
    text: str,
    model: Optional[str] = None,
    provider: Optional[str] = None,
    **kwargs
) -> Dict[str, Any]:
    """
    Entry point for all embeddings requests.
    """
    active_provider_name = provider or os.getenv("AI_PROVIDER", "gemini")
    active_provider = get_provider(active_provider_name)
    
    start_time = time.time()
    try:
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
            f"Provider: {active_provider_name} | "
            f"Model: {resp_model} | "
            f"Latency: {latency:.4f}s | "
            f"Usage: {usage}"
        )
        
        res["provider"] = active_provider_name
        res["latency"] = latency
        return res
    except Exception as exc:
        latency = time.time() - start_time
        logger.error(
            f"[AI Gateway] embeddings request failed | "
            f"Provider: {active_provider_name} | "
            f"Latency: {latency:.4f}s | "
            f"Error: {exc}"
        )
        raise exc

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
