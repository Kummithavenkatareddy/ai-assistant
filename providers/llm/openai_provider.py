import os
import requests
from typing import Optional, Dict, Any, List
from logs.logger import logger
from providers.llm.base import BaseProvider

class OpenAIProvider(BaseProvider):
    def __init__(self) -> None:
        self.base_url = "https://api.openai.com/v1"
        self.api_key = os.getenv("OPENAI_API_KEY")

    def _get_headers(self) -> Dict[str, str]:
        if not self.api_key:
            raise ValueError("OPENAI_API_KEY is not set in environment.")
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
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
        model_name = model or "gpt-4o-mini"

        messages = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})

        payload = {
            "model": model_name,
            "messages": messages,
            "temperature": temperature
        }

        if kwargs.get("response_format") == "json" or kwargs.get("response_mime_type") == "application/json":
            payload["response_format"] = {"type": "json_object"}

        logger.info(f"[OpenAIProvider] Querying OpenAI chat completions ({model_name})...")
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
        model_name = model or "gpt-4o-mini"

        import base64
        from PIL import Image
        import io

        if isinstance(image_data, Image.Image):
            buffered = io.BytesIO()
            image_data.save(buffered, format="JPEG")
            img_b64 = base64.b64encode(buffered.getvalue()).decode("utf-8")
        elif isinstance(image_data, bytes):
            img_b64 = base64.b64encode(image_data).decode("utf-8")
        else:
            img_b64 = str(image_data)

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
                                "url": f"data:image/jpeg;base64,{img_b64}"
                            }
                        }
                    ]
                }
            ],
            "temperature": kwargs.get("temperature", 0.3)
        }

        logger.info(f"[OpenAIProvider] Querying OpenAI vision completions ({model_name})...")
        response = requests.post(url, headers=headers, json=payload, timeout=kwargs.get("timeout", 30))
        response.raise_for_status()

        data = response.json()
        content = data["choices"][0]["message"]["content"]
        usage = data.get("usage", {})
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
        model_name = model or "text-embedding-3-small"

        payload = {
            "model": model_name,
            "input": text
        }

        logger.info(f"[OpenAIProvider] Querying OpenAI embeddings ({model_name})...")
        response = requests.post(url, headers=headers, json=payload, timeout=kwargs.get("timeout", 30))
        response.raise_for_status()

        data = response.json()
        emb = data["data"][0]["embedding"]
        usage = data.get("usage", {})
        return {
            "embedding": emb,
            "model": model_name,
            "usage": usage
        }

    def health(self) -> bool:
        if not self.api_key:
            return False
        try:
            url = f"{self.base_url}/models"
            headers = self._get_headers()
            response = requests.get(url, headers=headers, timeout=5)
            return response.status_code == 200
        except Exception:
            return False

    def available_models(self) -> List[str]:
        return ["gpt-4o", "gpt-4o-mini", "text-embedding-3-small"]
