import os
from typing import Optional
from providers.llm.base import BaseProvider
from providers.llm.gemini_provider import GeminiProvider
from providers.llm.ollama_provider import OllamaProvider
from providers.llm.openrouter_provider import OpenRouterProvider
from providers.llm.openai_provider import OpenAIProvider
from providers.llm.local_provider import LocalProvider

def get_provider(provider_name: Optional[str] = None) -> BaseProvider:
    """
    Returns an instance of BaseProvider based on the provided name
    or the AI_PROVIDER environment variable.
    """
    if not provider_name:
        provider_name = os.getenv("AI_PROVIDER", "local")
        
    provider_name = provider_name.lower().strip()
    
    if provider_name in ("local_conversation", "qwen3_conversation", "qwen3", "local_chat"):
        from providers.llm.local_conversation_provider import LocalConversationProvider
        return LocalConversationProvider()
    elif provider_name in ("local", "local_1", "offline"):
        from config.settings import get_local_endpoint_1, get_local_model_1
        return LocalProvider(endpoint=get_local_endpoint_1(), default_model=get_local_model_1(), provider_name="local_1")
    elif provider_name == "local_2":
        from config.settings import get_local_endpoint_2, get_local_model_2
        return LocalProvider(endpoint=get_local_endpoint_2(), default_model=get_local_model_2(), provider_name="local_2")
    elif provider_name == "ollama":
        return OllamaProvider()
    elif provider_name == "gemini":
        return GeminiProvider()
    elif provider_name == "openrouter":
        return OpenRouterProvider()
    elif provider_name in ("xai", "grok"):
        from providers.llm.xai_provider import XAIProvider
        return XAIProvider()
    elif provider_name == "openai":
        return OpenAIProvider()
    else:
        raise ValueError(f"Unknown AI provider: {provider_name}")

