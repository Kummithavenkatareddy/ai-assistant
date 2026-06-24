import json
import requests
from logs.logger import logger

def ask_ollama(prompt: str) -> str:
    """
    Sends prompt to local Llama 3 model via Ollama API.
    Returns raw response text.
    """
    url = "http://localhost:11434/api/chat"
    payload = {
        "model": "llama3",
        "messages": [
            {
                "role": "user",
                "content": prompt
            }
        ],
        "options": {
            "temperature": 0.1
        },
        "stream": False
    }

    try:
        logger.info(f"[OllamaClient] Querying Llama 3 with prompt length: {len(prompt)}")
        response = requests.post(url, json=payload, timeout=10)
        response.raise_for_status()
        data = response.json()
        content = data["message"]["content"]
        logger.debug(f"[OllamaClient] Received raw response: {content!r}")
        return content
    except Exception as exc:
        logger.warning(f"[OllamaClient] Primary llama3 call failed: {exc}. Retrying with model 'llama3:8b'...")
        payload["model"] = "llama3:8b"
        try:
            response = requests.post(url, json=payload, timeout=10)
            response.raise_for_status()
            data = response.json()
            content = data["message"]["content"]
            logger.debug(f"[OllamaClient] Received raw response (fallback model): {content!r}")
            return content
        except Exception as retry_exc:
            logger.error(f"[OllamaClient] Fallback llama3:8b call failed: {retry_exc}")
            raise retry_exc


class OllamaClient:
    """Ollama client wrapper matching assistant LLM interface."""
    def ask(self, prompt: str) -> str:
        return ask_ollama(prompt)
