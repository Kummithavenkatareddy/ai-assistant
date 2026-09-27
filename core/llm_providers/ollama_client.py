import providers.llm as ai
from logs.logger import logger

def ask_ollama(prompt: str) -> str:
    """
    Sends prompt to local Llama 3 model via Ollama API.
    Routes through AI Gateway.
    """
    res = ai.generate_chat(prompt=prompt, provider="ollama")
    return res["text"]


class OllamaClient:
    """Ollama client wrapper matching assistant LLM interface."""
    def ask(self, prompt: str) -> str:
        return ask_ollama(prompt)
