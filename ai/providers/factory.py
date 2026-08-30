import os
from typing import Optional
from ai.providers.base import BaseProvider
from ai.providers.gemini_provider import GeminiProvider
from ai.providers.ollama_provider import OllamaProvider
from ai.providers.openrouter_provider import OpenRouterProvider
from ai.providers.openai_provider import OpenAIProvider
from ai.providers.local_provider import LocalProvider

def get_provider(provider_name: Optional[str] = None) -> BaseProvider:
    """
    Returns an instance of BaseProvider based on the provided name
    or the AI_PROVIDER environment variable.
    """
    if not provider_name:
        provider_name = os.getenv("AI_PROVIDER", "local")
        
    provider_name = provider_name.lower().strip()
    
    if provider_name in ("local", "offline"):
        return LocalProvider()
    elif provider_name == "ollama":
        return OllamaProvider()
    elif provider_name == "gemini":
        return GeminiProvider()
    elif provider_name == "openrouter":
        return OpenRouterProvider()
    elif provider_name == "openai":
        return OpenAIProvider()
    else:
        raise ValueError(f"Unknown AI provider: {provider_name}")

