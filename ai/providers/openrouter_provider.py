import os
import base64
import io
import requests
from typing import Optional, Dict, Any, List
from logs.logger import logger
from ai.providers.base import BaseProvider

class OpenRouterProvider(BaseProvider):
    def __init__(self) -> None:
        base = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
        self.base_url = base.rstrip("/")
        self.api_key = os.getenv("OPENROUTER_API_KEY")

    def _get_headers(self) -> Dict[str, str]:
        if not self.api_key:
            raise ValueError("OPENROUTER_API_KEY is not set in environment.")
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/Kummithavenkatareddy/ai-assistant",
            "X-Title": "Buddy Assistant"
        }

    def chat(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        temperature: float = 0.1,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/chat/completions"
        headers = self._get_headers()

        model_name = model or os.getenv("CHAT_MODEL") or "google/gemini-2.5-flash"

        messages = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})

        payload = {
            "model": model_name,
            "messages": messages,
            "temperature": temperature
        }

        # Check response format
        if kwargs.get("response_format") == "json" or kwargs.get("response_mime_type") == "application/json":
            payload["response_format"] = {"type": "json_object"}

        logger.info(f"[OpenRouterProvider] Querying OpenRouter chat completions ({model_name})...")
        response = requests.post(url, headers=headers, json=payload, timeout=kwargs.get("timeout", 30))
        response.raise_for_status()

        data = response.json()
        content = data["choices"][0]["message"]["content"]
        usage = data.get("usage", {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0
        })

        return {
            "text": content.strip(),
            "model": model_name,
            "usage": usage
        }

    def vision(
        self,
        prompt: str,
        image_data: Any,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/chat/completions"
        headers = self._get_headers()

        model_name = model or os.getenv("VISION_MODEL") or "google/gemini-2.5-flash"

        # Convert PIL Image to base64 Data URL
        buffered = io.BytesIO()
        if hasattr(image_data, "mode") and image_data.mode in ("RGBA", "P"):
            image_data = image_data.convert("RGB")
        image_data.save(buffered, format="JPEG")
        img_str = base64.b64encode(buffered.getvalue()).decode("utf-8")
        data_url = f"data:image/jpeg;base64,{img_str}"

        payload = {
            "model": model_name,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": data_url
                            }
                        }
                    ]
                }
            ],
            "temperature": kwargs.get("temperature", 0.2)
        }

        if kwargs.get("response_format") == "json" or kwargs.get("response_mime_type") == "application/json":
            payload["response_format"] = {"type": "json_object"}

        logger.info(f"[OpenRouterProvider] Querying OpenRouter Vision ({model_name})...")
        response = requests.post(url, headers=headers, json=payload, timeout=kwargs.get("timeout", 45))
        response.raise_for_status()

        data = response.json()
        content = data["choices"][0]["message"]["content"]
        usage = data.get("usage", {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0
        })

        return {
            "text": content.strip(),
            "model": model_name,
            "usage": usage
        }

    def embeddings(
        self,
        text: str,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/embeddings"
        headers = self._get_headers()

        model_name = model or os.getenv("EMBEDDING_MODEL") or "google/text-embedding-004"

        payload = {
            "model": model_name,
            "input": text
        }

        logger.info(f"[OpenRouterProvider] Querying OpenRouter embeddings ({model_name})...")
        response = requests.post(url, headers=headers, json=payload, timeout=15)
        response.raise_for_status()

        data = response.json()
        embedding = data["data"][0]["embedding"]
        usage = data.get("usage", {
            "prompt_tokens": 0,
            "total_tokens": 0
        })

        return {
            "embedding": embedding,
            "model": model_name,
            "usage": usage
        }

    def health(self) -> bool:
        if not self.api_key:
            return False
        try:
            # Check models list API for verification
            headers = self._get_headers()
            response = requests.get(f"{self.base_url}/models", headers=headers, timeout=5)
            return response.status_code == 200
        except Exception:
            return False

    def available_models(self) -> List[str]:
        try:
            headers = self._get_headers()
            response = requests.get(f"{self.base_url}/models", headers=headers, timeout=5)
            if response.status_code == 200:
                data = response.json()
                return [m["id"] for m in data.get("data", [])]
        except Exception:
            pass
        return ["google/gemini-2.5-flash", "google/text-embedding-004"]
