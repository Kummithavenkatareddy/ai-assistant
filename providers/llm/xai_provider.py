"""
xAI / Grok Provider for Sam AI Gateway.
providers/llm/xai_provider.py

First-class OpenAI-compatible adapter for xAI (Grok).
Supports:
  - XAI_API_KEY
  - XAI_MODEL (defaults to 'grok-2-latest')
  - chat completions, multimodal vision, and embedding contracts.
"""

from __future__ import annotations

import os
import time
import base64
import io
from typing import Optional, Dict, Any, List

import requests
from logs.logger import logger
from providers.llm.base import BaseProvider


class XAIProvider(BaseProvider):
    """xAI (Grok) LLM Provider for Sam AI Gateway."""

    CANDIDATE_MODELS = [
        "grok-2-latest",
        "grok-beta",
        "grok-2-vision-1212",
    ]

    def __init__(
        self,
        api_key: Optional[str] = None,
        default_model: Optional[str] = None,
        base_url: str = "https://api.x.ai/v1",
    ) -> None:
        self.api_key = api_key or os.getenv("XAI_API_KEY", "").strip().strip("'\"")
        self.default_model = (
            default_model
            or os.getenv("XAI_MODEL", "").strip().strip("'\"")
            or "grok-2-latest"
        )
        self.base_url = base_url.rstrip("/")

    def _get_headers(self) -> Dict[str, str]:
        if not self.api_key:
            raise ValueError("XAI_API_KEY is not set in environment or configuration.")
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def chat(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        temperature: float = 0.1,
        model: Optional[str] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/chat/completions"
        headers = self._get_headers()
        model_name = model or self.default_model

        messages = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})

        payload: Dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "temperature": temperature,
        }

        if kwargs.get("max_tokens"):
            payload["max_tokens"] = kwargs["max_tokens"]

        if kwargs.get("response_format") == "json" or kwargs.get("response_mime_type") == "application/json":
            payload["response_format"] = {"type": "json_object"}

        timeout = kwargs.get("timeout", 30)
        logger.info(f"[XAIProvider] Querying xAI chat completions ({model_name})...")
        t_start = time.time()
        response = requests.post(url, headers=headers, json=payload, timeout=timeout)
        latency_ms = (time.time() - t_start) * 1000.0

        if response.status_code != 200:
            err_text = response.text[:300]
            logger.warning(f"[XAIProvider] Returned HTTP {response.status_code}: {err_text}")
            response.raise_for_status()

        data = response.json()
        choices = data.get("choices", [])
        if not choices:
            raise ValueError("No choices returned from xAI endpoint.")

        content = choices[0].get("message", {}).get("content", "")
        usage = data.get("usage", {
            "prompt_tokens": len(prompt) // 4,
            "completion_tokens": len(content) // 4,
            "total_tokens": (len(prompt) + len(content)) // 4,
        })
        resp_model = data.get("model", model_name)

        return {
            "text": content.strip(),
            "model": resp_model,
            "usage": usage,
            "latency_ms": latency_ms,
            "provider": "xai",
        }

    def vision(
        self,
        prompt: str,
        image_data: Any,
        model: Optional[str] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/chat/completions"
        headers = self._get_headers()
        model_name = model or "grok-2-vision-1212"

        b64_img = ""
        try:
            if isinstance(image_data, str):
                b64_img = image_data
            elif hasattr(image_data, "save"):
                buf = io.BytesIO()
                image_data.save(buf, format="JPEG")
                b64_img = base64.b64encode(buf.getvalue()).decode("utf-8")
        except Exception as exc:
            raise ValueError(f"Failed to encode image for xAI vision: {exc}") from exc

        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64_img}"}},
                ],
            }
        ]

        payload = {
            "model": model_name,
            "messages": messages,
            "max_tokens": kwargs.get("max_tokens", 1024),
        }

        timeout = kwargs.get("timeout", 30)
        t_start = time.time()
        response = requests.post(url, headers=headers, json=payload, timeout=timeout)
        latency_ms = (time.time() - t_start) * 1000.0

        if response.status_code != 200:
            response.raise_for_status()

        data = response.json()
        content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
        usage = data.get("usage", {
            "prompt_tokens": len(prompt) // 4,
            "completion_tokens": len(content) // 4,
            "total_tokens": (len(prompt) + len(content)) // 4,
        })
        resp_model = data.get("model", model_name)

        return {
            "text": content.strip(),
            "model": resp_model,
            "usage": usage,
            "latency_ms": latency_ms,
            "provider": "xai",
        }

    def embeddings(
        self,
        text: str,
        model: Optional[str] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/embeddings"
        headers = self._get_headers()
        model_name = model or "embedding-1"

        payload = {
            "model": model_name,
            "input": text,
        }

        timeout = kwargs.get("timeout", 15)
        response = requests.post(url, headers=headers, json=payload, timeout=timeout)
        if response.status_code != 200:
            response.raise_for_status()

        data = response.json()
        embedding = data.get("data", [{}])[0].get("embedding", [])
        return {
            "embedding": embedding,
            "model": model_name,
            "usage": data.get("usage", {}),
            "provider": "xai",
        }

    def health(self) -> bool:
        """Checks if xAI endpoint is reachable."""
        if not self.api_key:
            return False
        try:
            url = f"{self.base_url}/models"
            headers = self._get_headers()
            resp = requests.get(url, headers=headers, timeout=5)
            return resp.status_code == 200
        except Exception:
            return False

    def available_models(self) -> List[str]:
        """Returns candidate models for xAI."""
        return list(self.CANDIDATE_MODELS)

