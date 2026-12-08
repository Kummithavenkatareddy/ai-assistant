import os
import base64
import io
import requests
import threading
from typing import Optional, Dict, Any, List
from logs.logger import logger
from providers.llm.base import BaseProvider

class OllamaProvider(BaseProvider):
    def __init__(self) -> None:
        self.base_url = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
        self.default_chat_models = ["llama3", "llama3:8b", "qwen3:8b"]
        self.default_vision_models = ["qwen2.5-vl:7b", "llava:latest", "llava"]
        self._session = requests.Session()
        self._session_lock = threading.Lock()

    def close(self) -> None:
        """Closes pooled HTTP session cleanly."""
        with self._session_lock:
            try:
                self._session.close()
            except Exception:
                pass

    def _get(self, url: str, timeout: Any):
        return self._session.get(url, timeout=timeout)

    def _post(self, url: str, json: Dict[str, Any], timeout: Any):
        return self._session.post(url, json=json, timeout=timeout)

    def chat(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        temperature: float = 0.1,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/api/chat"

        # Construct models to try
        models_to_try = []
        if model:
            models_to_try.append(model)
        else:
            env_model = os.getenv("OLLAMA_CHAT_MODEL")
            if env_model:
                models_to_try.append(env_model)
            models_to_try.extend(self.default_chat_models)

        messages = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})

        last_error = None
        for i, model_name in enumerate(models_to_try):
            payload = {
                "model": model_name,
                "messages": messages,
                "options": {
                    "temperature": temperature
                },
                "stream": False
            }
            try:
                logger.info(f"[OllamaProvider] Querying {model_name}...")
                response = self._post(url, json=payload, timeout=kwargs.get("timeout", 15))
                response.raise_for_status()
                data = response.json()
                content = data["message"]["content"]
                
                # Extract usage if returned by Ollama
                usage = {
                    "prompt_tokens": data.get("prompt_eval_count", 0),
                    "completion_tokens": data.get("eval_count", 0),
                    "total_tokens": data.get("prompt_eval_count", 0) + data.get("eval_count", 0)
                }
                
                return {
                    "text": content.strip(),
                    "model": model_name,
                    "usage": usage
                }
            except Exception as exc:
                logger.warning(f"[OllamaProvider] Call failed with model {model_name}: {exc}")
                last_error = exc
                if i < len(models_to_try) - 1:
                    logger.info(f"[OllamaProvider] Retrying with model: {models_to_try[i+1]}")
                    continue

        raise last_error or RuntimeError("Ollama chat fallback chain exhausted.")

    def vision(
        self,
        prompt: str,
        image_data: Any,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/api/chat"

        # Convert PIL Image to base64 JPEG
        buffered = io.BytesIO()
        if hasattr(image_data, "mode") and image_data.mode in ("RGBA", "P"):
            image_data = image_data.convert("RGB")
        image_data.save(buffered, format="JPEG")
        img_str = base64.b64encode(buffered.getvalue()).decode("utf-8")

        models_to_try = []
        if model:
            models_to_try.append(model)
        else:
            env_model = os.getenv("OLLAMA_VISION_MODEL")
            if env_model:
                models_to_try.append(env_model)
            models_to_try.extend(self.default_vision_models)

        last_error = None
        for i, model_name in enumerate(models_to_try):
            payload = {
                "model": model_name,
                "messages": [
                    {
                        "role": "user",
                        "content": prompt,
                        "images": [img_str]
                    }
                ],
                "stream": False,
                "options": {
                    "temperature": kwargs.get("temperature", 0.2)
                }
            }
            try:
                logger.info(f"[OllamaProvider] Querying Ollama Vision {model_name}...")
                response = self._post(url, json=payload, timeout=kwargs.get("timeout", 45))
                response.raise_for_status()
                data = response.json()
                content = data["message"]["content"]
                
                usage = {
                    "prompt_tokens": data.get("prompt_eval_count", 0),
                    "completion_tokens": data.get("eval_count", 0),
                    "total_tokens": data.get("prompt_eval_count", 0) + data.get("eval_count", 0)
                }
                
                return {
                    "text": content.strip(),
                    "model": model_name,
                    "usage": usage
                }
            except Exception as exc:
                logger.warning(f"[OllamaProvider] Vision call failed with model {model_name}: {exc}")
                last_error = exc
                if i < len(models_to_try) - 1:
                    continue

        raise last_error or RuntimeError("Ollama vision fallback chain exhausted.")

    def embeddings(
        self,
        text: str,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/api/embeddings"
        model_name = model or os.getenv("EMBEDDING_MODEL") or "all-minilm"
        
        payload = {
            "model": model_name,
            "prompt": text
        }
        
        try:
            logger.info(f"[OllamaProvider] Generating embeddings via {model_name}...")
            response = self._post(url, json=payload, timeout=2)
            response.raise_for_status()
            data = response.json()
            embedding = data.get("embedding", [])
            
            return {
                "embedding": embedding,
                "model": model_name,
                "usage": {
                    "prompt_tokens": len(text) // 4,
                    "total_tokens": len(text) // 4
                }
            }
        except Exception as exc:
            logger.error(f"[OllamaProvider] Embeddings failed: {exc}")
            raise exc

    def health(self) -> bool:
        try:
            response = self._get(f"{self.base_url}/api/tags", timeout=3)
            return response.status_code == 200
        except Exception:
            return False

    def available_models(self) -> List[str]:
        try:
            response = self._get(f"{self.base_url}/api/tags", timeout=3)
            if response.status_code == 200:
                data = response.json()
                return [m["name"] for m in data.get("models", [])]
        except Exception:
            pass
        return self.default_chat_models + self.default_vision_models
