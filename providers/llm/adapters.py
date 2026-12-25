"""
Provider Adapter Architecture for Sam's LLM Gateway.

Decouples Sam application logic from inference provider protocols.
Both OpenRouter and Local endpoints reuse the OpenAICompatibleAdapter.

The application treats all inference targets uniformly:
    Cloud model  = endpoint
    Local model  = endpoint
    Remote model = endpoint
"""

from __future__ import annotations

import os
import json
import time
import base64
import io
from abc import ABC, abstractmethod
from enum import Enum
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List, Tuple, Union

import requests
from logs.logger import logger


# ── Provider Status & Response Metadata ─────────────────────────────────────

class ProviderStatus(str, Enum):
    """Explicit provider availability states."""
    CONFIGURED = "CONFIGURED"
    AVAILABLE = "AVAILABLE"
    UNAVAILABLE = "UNAVAILABLE"
    DEGRADED = "DEGRADED"


@dataclass
class LLMResponse:
    """Unified response container with metadata across all providers."""
    provider: str
    model: str
    response_text: str
    latency_ms: float
    success: bool = True
    error: Optional[str] = None
    usage: Dict[str, Any] = field(default_factory=lambda: {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})
    endpoint: Optional[str] = None
    request_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """Backward-compatible dict representation matching existing Sam call sites."""
        return {
            "text": self.response_text,
            "model": self.model,
            "provider": self.provider,
            "latency": self.latency_ms / 1000.0,
            "latency_ms": self.latency_ms,
            "usage": self.usage,
            "success": self.success,
            "error": self.error,
            "endpoint": self.endpoint,
            "request_id": self.request_id,
        }


# ── Base Adapter ────────────────────────────────────────────────────────────

class LLMProviderAdapter(ABC):
    """Abstract adapter interface for an external LLM endpoint."""

    @abstractmethod
    def chat(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        temperature: float = 0.1,
        model: Optional[str] = None,
        timeout: float = 30.0,
        **kwargs
    ) -> LLMResponse:
        """Sends chat generation request to the endpoint."""
        pass

    @abstractmethod
    def check_availability(self, timeout: float = 2.0) -> Tuple[ProviderStatus, str]:
        """Probes the endpoint to determine real-time availability."""
        pass


# ── OpenAI-Compatible Adapter ───────────────────────────────────────────────

class OpenAICompatibleAdapter(LLMProviderAdapter):
    """
    Standardized adapter for any OpenAI-compatible HTTP inference endpoint.
    Used for:
    - External local-ai server (http://127.0.0.1:8000/v1)
    - OpenRouter (https://openrouter.ai/api/v1)
    - Any remote OpenAI-compatible server (vLLM, Ollama, llama.cpp, etc.)
    """

    def __init__(
        self,
        provider_name: str,
        endpoint: str,
        default_model: str,
        api_key: Optional[str] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        timeout: float = 30.0,
    ) -> None:
        self.provider_name = provider_name.lower().strip()
        self.endpoint = endpoint.rstrip("/")
        self.default_model = default_model
        self.api_key = api_key
        self.extra_headers = extra_headers or {}
        self.default_timeout = timeout
        self._session = requests.Session()

    def close(self) -> None:
        """Closes underlying pooled HTTP session."""
        try:
            self._session.close()
        except Exception:
            pass

    def _get_headers(self) -> Dict[str, str]:
        headers = {
            "Content-Type": "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        headers.update(self.extra_headers)
        return headers

    def check_availability(self, timeout: float = 2.0) -> Tuple[ProviderStatus, str]:
        """
        Lightweight health check against GET /models or GET /health.
        Does NOT block or crash if endpoint is unreachable.
        """
        if not self.endpoint:
            return ProviderStatus.CONFIGURED, "No endpoint configured"

        # Try GET /models
        probe_urls = [
            f"{self.endpoint}/models",
            f"{self.endpoint.replace('/v1', '')}/health",
            f"{self.endpoint}/health",
        ]
        headers = self._get_headers()

        last_error = ""
        for url in probe_urls:
            try:
                resp = self._session.get(url, headers=headers, timeout=timeout)
                if resp.status_code == 200:
                    return ProviderStatus.AVAILABLE, f"Reachable at {self.endpoint}"
                elif resp.status_code in (401, 403):
                    return ProviderStatus.DEGRADED, f"Auth required/failed (HTTP {resp.status_code})"
                else:
                    last_error = f"HTTP {resp.status_code}"
            except requests.exceptions.ConnectionError:
                last_error = "Connection refused (server offline)"
            except requests.exceptions.Timeout:
                last_error = f"Probe timed out after {timeout}s"
            except Exception as exc:
                last_error = str(exc)

        return ProviderStatus.UNAVAILABLE, last_error

    def chat(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        temperature: float = 0.1,
        model: Optional[str] = None,
        timeout: Optional[float] = None,
        **kwargs
    ) -> LLMResponse:
        t_start = time.time()
        target_model = model or self.default_model
        req_timeout = timeout or kwargs.get("timeout") or self.default_timeout
        request_id = kwargs.get("latency_request_id") or kwargs.get("request_id")

        url = f"{self.endpoint}/chat/completions"
        headers = self._get_headers()

        messages = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})

        payload: Dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "temperature": temperature,
        }

        if kwargs.get("max_tokens"):
            payload["max_tokens"] = kwargs["max_tokens"]

        if kwargs.get("response_format") == "json" or kwargs.get("response_mime_type") == "application/json":
            payload["response_format"] = {"type": "json_object"}
        elif isinstance(kwargs.get("response_format"), dict):
            payload["response_format"] = kwargs["response_format"]

        try:
            logger.info(
                f"[OpenAICompatibleAdapter] Requesting {self.provider_name.upper()} ({target_model}) at {url}"
            )
            resp = self._session.post(url, headers=headers, json=payload, timeout=req_timeout)
            latency_ms = (time.time() - t_start) * 1000.0

            if resp.status_code != 200:
                err_text = resp.text[:300]
                logger.warning(
                    f"[OpenAICompatibleAdapter] {self.provider_name.upper()} returned HTTP {resp.status_code}: {err_text}"
                )
                return LLMResponse(
                    provider=self.provider_name,
                    model=target_model,
                    response_text="",
                    latency_ms=latency_ms,
                    success=False,
                    error=f"HTTP {resp.status_code}: {err_text}",
                    endpoint=self.endpoint,
                    request_id=request_id,
                )

            data = resp.json()
            choices = data.get("choices", [])
            if not choices:
                return LLMResponse(
                    provider=self.provider_name,
                    model=target_model,
                    response_text="",
                    latency_ms=latency_ms,
                    success=False,
                    error="No choices returned from endpoint",
                    endpoint=self.endpoint,
                    request_id=request_id,
                )

            content = choices[0].get("message", {}).get("content", "")
            usage = data.get("usage", {
                "prompt_tokens": len(prompt) // 4,
                "completion_tokens": len(content) // 4,
                "total_tokens": (len(prompt) + len(content)) // 4,
            })
            resp_model = data.get("model", target_model)

            return LLMResponse(
                provider=self.provider_name,
                model=resp_model,
                response_text=content.strip(),
                latency_ms=latency_ms,
                success=True,
                usage=usage,
                endpoint=self.endpoint,
                request_id=request_id,
            )

        except requests.exceptions.ConnectionError as conn_err:
            latency_ms = (time.time() - t_start) * 1000.0
            msg = f"Connection refused to {self.endpoint}. Server may be offline."
            logger.warning(f"[OpenAICompatibleAdapter] {self.provider_name.upper()} offline: {msg}")
            return LLMResponse(
                provider=self.provider_name,
                model=target_model,
                response_text="",
                latency_ms=latency_ms,
                success=False,
                error=msg,
                endpoint=self.endpoint,
                request_id=request_id,
            )
        except requests.exceptions.Timeout as time_err:
            latency_ms = (time.time() - t_start) * 1000.0
            msg = f"Endpoint {self.endpoint} timed out after {req_timeout}s"
            logger.warning(f"[OpenAICompatibleAdapter] {self.provider_name.upper()} timeout: {msg}")
            return LLMResponse(
                provider=self.provider_name,
                model=target_model,
                response_text="",
                latency_ms=latency_ms,
                success=False,
                error=msg,
                endpoint=self.endpoint,
                request_id=request_id,
            )
        except Exception as exc:
            latency_ms = (time.time() - t_start) * 1000.0
            logger.error(f"[OpenAICompatibleAdapter] {self.provider_name.upper()} error: {exc}")
            return LLMResponse(
                provider=self.provider_name,
                model=target_model,
                response_text="",
                latency_ms=latency_ms,
                success=False,
                error=str(exc),
                endpoint=self.endpoint,
                request_id=request_id,
            )

    MAX_VISION_IMAGE_BASE64_BYTES = 10 * 1024 * 1024

    def vision(
        self,
        prompt: str,
        image_data: Any,
        model: Optional[str] = None,
        **kwargs
    ) -> LLMResponse:
        """Multimodal image reasoning through standard OpenAI image payload."""
        t_start = time.time()
        target_model = model or self.default_model
        req_timeout = kwargs.get("timeout") or self.default_timeout

        # Convert image to bounded base64 data URL (never fetch arbitrary remote/file URLs)
        b64_img = ""
        mime_type = "image/jpeg"
        try:
            if isinstance(image_data, str):
                raw_str = image_data.strip()
                low_str = raw_str.lower()
                if low_str.startswith(("http://", "https://", "file://")):
                    raise ValueError("Remote or file image URLs are not permitted in vision payloads.")
                if low_str.startswith("data:") and ";base64," in low_str:
                    hdr, b64_part = raw_str.split(";base64,", 1)
                    mime_cand = hdr[5:].strip().lower()
                    if not mime_cand.startswith("image/"):
                        raise ValueError("Unsupported data URL MIME type.")
                    mime_type = mime_cand
                    b64_img = b64_part.strip()
                else:
                    b64_img = raw_str
            elif isinstance(image_data, (bytes, bytearray)):
                b64_img = base64.b64encode(bytes(image_data)).decode("utf-8")
            elif hasattr(image_data, "save"):
                buf = io.BytesIO()
                image_data.save(buf, format="JPEG")
                b64_img = base64.b64encode(buf.getvalue()).decode("utf-8")
            else:
                raise ValueError(f"Unsupported image_data type: {type(image_data).__name__}")
            if not b64_img:
                raise ValueError("Empty image payload.")
            if len(b64_img) > self.MAX_VISION_IMAGE_BASE64_BYTES:
                raise ValueError(
                    f"Image base64 payload exceeds bound ({len(b64_img)} > {self.MAX_VISION_IMAGE_BASE64_BYTES} bytes)."
                )
        except Exception as exc:
            return LLMResponse(
                provider=self.provider_name,
                model=target_model,
                response_text="",
                latency_ms=0.0,
                success=False,
                error=f"Failed to encode image: {exc}",
                endpoint=self.endpoint,
            )

        url = f"{self.endpoint}/chat/completions"
        headers = self._get_headers()

        messages: List[Dict[str, Any]] = []
        system_instruction = kwargs.get("system_instruction")
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64_img}"}},
                ],
            }
        )

        payload: Dict[str, Any] = {
            "model": target_model,
            "messages": messages,
            "max_tokens": kwargs.get("max_tokens", 1024),
        }
        if "temperature" in kwargs and kwargs["temperature"] is not None:
            payload["temperature"] = float(kwargs["temperature"])
        if kwargs.get("response_format") == "json" or kwargs.get("response_mime_type") == "application/json":
            payload["response_format"] = {"type": "json_object"}
        elif isinstance(kwargs.get("response_format"), dict):
            payload["response_format"] = kwargs["response_format"]

        try:
            resp = self._session.post(url, headers=headers, json=payload, timeout=req_timeout)
            latency_ms = (time.time() - t_start) * 1000.0
            if resp.status_code == 200:
                data = resp.json()
                content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
                usage = data.get("usage", {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})
                resp_model = data.get("model", target_model)
                return LLMResponse(
                    provider=self.provider_name,
                    model=resp_model,
                    response_text=content.strip(),
                    latency_ms=latency_ms,
                    success=True,
                    usage=usage,
                    endpoint=self.endpoint,
                )
            else:
                return LLMResponse(
                    provider=self.provider_name,
                    model=target_model,
                    response_text="",
                    latency_ms=latency_ms,
                    success=False,
                    error=f"HTTP {resp.status_code}: {resp.text[:200]}",
                    endpoint=self.endpoint,
                )
        except Exception as exc:
            latency_ms = (time.time() - t_start) * 1000.0
            return LLMResponse(
                provider=self.provider_name,
                model=target_model,
                response_text="",
                latency_ms=latency_ms,
                success=False,
                error=str(exc),
                endpoint=self.endpoint,
            )
