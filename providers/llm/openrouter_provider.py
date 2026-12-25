import os
import base64
import io
import requests
from requests.adapters import HTTPAdapter
import threading
from typing import Optional, Dict, Any, List
from logs.logger import logger
from providers.llm.base import BaseProvider

_ORIG_REQUESTS_POST = requests.post
_SHARED_HTTP_SESSION: Optional[requests.Session] = None
_SESSION_LOCK = threading.Lock()


def get_openrouter_http_session() -> requests.Session:
    """Return a shared pooled HTTP session for OpenRouter connection reuse."""
    global _SHARED_HTTP_SESSION
    with _SESSION_LOCK:
        if _SHARED_HTTP_SESSION is None:
            sess = requests.Session()
            adapter = HTTPAdapter(pool_connections=4, pool_maxsize=8)
            sess.mount("https://", adapter)
            sess.mount("http://", adapter)
            _SHARED_HTTP_SESSION = sess
        return _SHARED_HTTP_SESSION


def close_openrouter_http_session() -> None:
    """Close and clear the shared OpenRouter HTTP session."""
    global _SHARED_HTTP_SESSION
    with _SESSION_LOCK:
        sess = _SHARED_HTTP_SESSION
        _SHARED_HTTP_SESSION = None
    if sess is not None:
        try:
            sess.close()
        except Exception:
            pass

import json
import time

_model_cooldowns: Dict[str, float] = {}
_unavailable_models: set = set()

def set_model_cooldown(model_name: str, duration_seconds: float = 60.0) -> None:
    """Sets a temporary cooldown period for a specific model."""
    _model_cooldowns[model_name] = time.time() + duration_seconds
    logger.warning(
        f"[OpenRouterProvider] Model '{model_name}' cooldown set for {duration_seconds:.1f}s."
    )

def mark_model_unavailable(model_name: str, reason: str = "HTTP 404 Not Found") -> None:
    """Marks a model as unavailable for the current runtime session (e.g. obsolete/404)."""
    _unavailable_models.add(model_name)
    logger.warning(
        f"[OpenRouterProvider] Model '{model_name}' marked unavailable for session. Reason: {reason}"
    )

def is_model_available(model_name: str) -> bool:
    """Checks if a model is currently available (not unavailable and not in cooldown)."""
    if model_name in _unavailable_models:
        return False
    cooldown_until = _model_cooldowns.get(model_name, 0.0)
    return time.time() >= cooldown_until

def reset_model_availability() -> None:
    """Resets all model availability states (for testing and session recovery)."""
    _unavailable_models.clear()
    _model_cooldowns.clear()

DEFAULT_FREE_CHAT_MODELS = [
    "openrouter/free",
]

DEFAULT_FREE_VISION_MODELS = [
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3.5-super-vl:free",
    "openrouter/free",
]

_CACHED_FREE_VISION_MODELS: Optional[List[str]] = None
_CACHED_FREE_VISION_AT: float = 0.0
_VISION_CATALOG_TTL_SEC: float = 900.0


def discover_free_vision_models(
    base_url: str = "https://openrouter.ai/api/v1",
    *,
    require_structured_outputs: bool = False,
    timeout: float = 4.0,
) -> List[str]:
    """
    Queries the OpenRouter public models catalog to verify zero-price,
    image-capable models instead of relying solely on stale hardcoded lists.
    Falls back to env override / DEFAULT_FREE_VISION_MODELS if offline.
    """
    global _CACHED_FREE_VISION_MODELS, _CACHED_FREE_VISION_AT
    env_override = os.getenv("OPENROUTER_FREE_VISION_MODELS", "").strip()
    if env_override:
        parsed = [m.strip().strip('"').strip("'") for m in env_override.split(",") if m.strip()]
        if parsed:
            return parsed

    now = time.time()
    if _CACHED_FREE_VISION_MODELS and (now - _CACHED_FREE_VISION_AT) < _VISION_CATALOG_TTL_SEC:
        return list(_CACHED_FREE_VISION_MODELS)

    try:
        resp = get_openrouter_http_session().get(f"{base_url.rstrip('/')}/models", timeout=timeout)
        if resp.status_code == 200:
            rows = resp.json().get("data", [])
            found: List[str] = []
            for m in rows:
                if not isinstance(m, dict):
                    continue
                mid = str(m.get("id") or "").strip()
                if not mid or "lyria" in mid.lower():
                    continue
                pricing = m.get("pricing") or {}
                if str(pricing.get("prompt")) != "0" or str(pricing.get("completion")) != "0":
                    continue
                in_mods = (m.get("architecture") or {}).get("input_modalities") or []
                if "image" not in in_mods:
                    continue
                if require_structured_outputs:
                    params = m.get("supported_parameters") or []
                    if "response_format" not in params and "structured_outputs" not in params:
                        continue
                found.append(mid)
            if found:
                # Prefer known reliable order + openrouter/free fallback
                preferred = [m for m in DEFAULT_FREE_VISION_MODELS if m in found]
                extras = [m for m in found if m not in preferred]
                ordered = preferred + extras
                _CACHED_FREE_VISION_MODELS = ordered
                _CACHED_FREE_VISION_AT = now
                return list(ordered)
    except Exception as exc:
        logger.debug(f"[OpenRouterProvider] Live free vision catalog check failed: {exc}")

    return list(DEFAULT_FREE_VISION_MODELS)

class OpenRouterProvider(BaseProvider):
    def __init__(self) -> None:
        base = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
        self.base_url = base.rstrip("/")
        raw_key = os.getenv("OPENROUTER_API_KEY", "")
        self.api_key = raw_key.strip().strip('"').strip("'") if raw_key else None
        try:
            from config.settings import get_openrouter_free_models_info
            models, source = get_openrouter_free_models_info()
            logger.info(
                f"[OpenRouterProvider] Initialized with primary model='{models[0]}' "
                f"candidates={models} (source: {source})"
            )
        except Exception:
            logger.info(f"[OpenRouterProvider] Initialized with default candidates={DEFAULT_FREE_CHAT_MODELS}")

    def _get_headers(self) -> Dict[str, str]:
        raw_key = os.getenv("OPENROUTER_API_KEY", "")
        self.api_key = raw_key.strip().strip('"').strip("'") if raw_key else None

        if not self.api_key:
            raise ValueError("OPENROUTER_API_KEY is not set in environment.")
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/Kummithavenkatareddy/ai-assistant",
            "X-Title": "sam Assistant"
        }

    def close(self) -> None:
        """Close pooled HTTP transport session cleanly."""
        close_openrouter_http_session()

    def _http_post(self, url: str, *, headers: Dict[str, str], json: Dict[str, Any], timeout: Any, stream: bool = False):
        # Preserve unittest.mock.patch("providers.llm.openrouter_provider.requests.post") cleanly.
        if requests.post is not _ORIG_REQUESTS_POST:
            return requests.post(url, headers=headers, json=json, timeout=timeout, stream=stream)
        return get_openrouter_http_session().post(url, headers=headers, json=json, timeout=timeout, stream=stream)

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

        if model:
            candidate_models = [model]
        else:
            try:
                from config.settings import get_openrouter_free_models
                candidate_models = get_openrouter_free_models()
            except Exception:
                candidate_models = list(DEFAULT_FREE_CHAT_MODELS)

        # Filter out models currently in cooldown or marked unavailable (e.g. 404)
        available_models = [m for m in candidate_models if is_model_available(m)]
        models_to_try = available_models
        if not models_to_try:
            logger.warning("[OpenRouterProvider] All candidate OpenRouter chat models are unavailable or in cooldown.")
            raise RuntimeError("All candidate OpenRouter chat models are unavailable or in cooldown.")

        messages = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})

        latency_request_id = kwargs.get("latency_request_id")
        enable_stream = kwargs.get("stream", True)

        last_exc = None
        for i, model_name in enumerate(models_to_try):
            payload = {
                "model": model_name,
                "messages": messages,
                "temperature": temperature,
            }

            if kwargs.get("response_format") == "json" or kwargs.get("response_mime_type") == "application/json":
                payload["response_format"] = {"type": "json_object"}

            logger.info(f"[OpenRouterProvider] Querying OpenRouter chat completions ({model_name})...")

            cancel_tok = kwargs.get("cancellation_token")
            if cancel_tok and getattr(cancel_tok, "is_cancelled", False):
                return {
                    "text": "",
                    "model": model_name,
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                    "streamed": False,
                    "cancelled": True,
                }

            # Try streaming mode first if requested
            if enable_stream:
                try:
                    payload["stream"] = True
                    req_timeout = kwargs.get("timeout", (3.5, 10.0))
                    resp = self._http_post(
                        url,
                        headers=headers,
                        json=payload,
                        timeout=req_timeout,
                        stream=True,
                    )
                    resp.raise_for_status()

                    accumulated_content: List[str] = []
                    first_token_marked = False
                    on_text_chunk = kwargs.get("on_text_chunk")
                    usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

                    for line in resp.iter_lines():
                        if cancel_tok and getattr(cancel_tok, "is_cancelled", False):
                            try:
                                resp.close()
                            except Exception:
                                pass
                            return {
                                "text": "".join(accumulated_content).strip(),
                                "model": model_name,
                                "usage": usage,
                                "streamed": True,
                                "cancelled": True,
                            }
                        if not line:
                            continue
                        line_str = line.decode("utf-8") if isinstance(line, bytes) else str(line)
                        if not line_str.startswith("data: "):
                            continue
                        data_str = line_str[6:].strip()
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                            choices = chunk.get("choices", [])
                            if choices:
                                delta = choices[0].get("delta", {})
                                # Plain text delta (standard OpenAI format)
                                token = delta.get("content", "")
                                if isinstance(token, str) and token:
                                    if not first_token_marked:
                                        first_token_marked = True
                                        if latency_request_id:
                                            try:
                                                from core.latency_instrumentation import mark
                                                mark(latency_request_id, "MODEL_FIRST_TOKEN")
                                            except Exception:
                                                pass
                                    accumulated_content.append(token)
                                    if callable(on_text_chunk):
                                        try:
                                            on_text_chunk(token)
                                        except Exception:
                                            pass
                                # Claude extended-thinking: content may be a list of typed blocks
                                elif isinstance(token, list):
                                    for block in token:
                                        if isinstance(block, dict) and block.get("type") == "text":
                                            t = block.get("text", "")
                                            if t:
                                                if not first_token_marked:
                                                    first_token_marked = True
                                                    if latency_request_id:
                                                        try:
                                                            from core.latency_instrumentation import mark
                                                            mark(latency_request_id, "MODEL_FIRST_TOKEN")
                                                        except Exception:
                                                            pass
                                                accumulated_content.append(t)
                                                if callable(on_text_chunk):
                                                    try:
                                                        on_text_chunk(t)
                                                    except Exception:
                                                        pass
                            if chunk.get("usage"):
                                usage = chunk.get("usage")
                        except Exception:
                            continue

                    full_text = "".join(accumulated_content).strip()
                    if full_text:
                        return {
                            "text": full_text,
                            "model": model_name,
                            "usage": usage,
                            "streamed": True,
                        }
                    else:
                        logger.warning(f"[OpenRouterProvider] Streaming returned empty response for {model_name}. Retrying non-streaming...")
                except requests.exceptions.HTTPError:
                    raise
                except requests.exceptions.Timeout:
                    raise
                except Exception as stream_err:
                    if cancel_tok and getattr(cancel_tok, "is_cancelled", False):
                        return {
                            "text": "",
                            "model": model_name,
                            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                            "streamed": True,
                            "cancelled": True,
                        }
                    logger.debug(f"[OpenRouterProvider] Streaming error ({model_name}): {stream_err}. Falling back to standard...")

            if cancel_tok and getattr(cancel_tok, "is_cancelled", False):
                return {
                    "text": "",
                    "model": model_name,
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                    "streamed": False,
                    "cancelled": True,
                }

            # Fallback or standard non-streaming
            try:
                payload["stream"] = False
                response = self._http_post(
                    url,
                    headers=headers,
                    json=payload,
                    timeout=kwargs.get("timeout", (3.5, 10.0)),
                    stream=False,
                )
                response.raise_for_status()

                data = response.json()
                raw_content = data["choices"][0]["message"].get("content") or ""
                # Claude extended-thinking: content may be a list of typed blocks
                if isinstance(raw_content, list):
                    text_parts = [
                        block.get("text", "")
                        for block in raw_content
                        if isinstance(block, dict) and block.get("type") == "text"
                    ]
                    content = " ".join(text_parts).strip()
                else:
                    content = str(raw_content).strip()

                if not content:
                    logger.warning(
                        f"[OpenRouterProvider] Non-streaming response returned empty content "
                        f"for {model_name}. Trying next model if available."
                    )
                    if i < len(models_to_try) - 1:
                        continue
                    raise RuntimeError(
                        f"model output error: model output must contain either output text or tool calls, "
                        f"these cannot both be empty (model={model_name})"
                    )

                usage = data.get("usage", {
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0
                })

                return {
                    "text": content.strip(),
                    "model": model_name,
                    "usage": usage,
                    "streamed": False,
                }
            except requests.exceptions.HTTPError as http_err:
                last_exc = http_err
                status_code = getattr(http_err.response, "status_code", None)
                if status_code in (402, 429):
                    set_model_cooldown(model_name, 60.0)
                    logger.warning(
                        f"[OpenRouterProvider] Model '{model_name}' rate limited (HTTP {status_code}). "
                        f"Placed in 60s cooldown."
                    )
                    raise http_err
                if status_code == 404:
                    mark_model_unavailable(model_name, reason="HTTP 404 Not Found")
                    logger.warning(
                        f"[OpenRouterProvider] Model '{model_name}' returned HTTP 404 Not Found. "
                        f"Marked as unavailable for this session."
                    )
                    if i < len(models_to_try) - 1:
                        logger.info(f"[OpenRouterProvider] Cascading to next fallback model '{models_to_try[i + 1]}'...")
                        continue
                    raise http_err
                raise
            except Exception as exc:
                last_exc = exc
                set_model_cooldown(model_name, 30.0)
                if i < len(models_to_try) - 1:
                    logger.warning(
                        f"[OpenRouterProvider] Model '{model_name}' failed: {exc}. "
                        f"Trying next fallback model '{models_to_try[i + 1]}'..."
                    )
                    continue
                raise

        raise last_exc or RuntimeError("All OpenRouter chat models failed.")

    def vision(
        self,
        prompt: str,
        image_data: Any,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        url = f"{self.base_url}/chat/completions"
        headers = self._get_headers()

        if model:
            models_to_try = [model]
        else:
            configured = os.getenv("VISION_MODEL", "").strip().strip('"').strip("'")
            models_to_try = []
            if configured:
                models_to_try.append(configured)
            catalog_models = (
                discover_free_vision_models(
                    self.base_url,
                    require_structured_outputs=bool(
                        kwargs.get("response_format") == "json"
                        or kwargs.get("response_mime_type") == "application/json"
                    ),
                )
                if os.getenv("OPENROUTER_QUERY_CATALOG_VISION", "1").strip().lower() in ("1", "true", "yes")
                and os.getenv("TESTING", "").strip() != "1"
                else list(DEFAULT_FREE_VISION_MODELS)
            )
            for m in catalog_models:
                if m not in models_to_try:
                    models_to_try.append(m)

        # Filter out models currently in cooldown or marked unavailable (e.g. 404)
        available_models = [m for m in models_to_try if is_model_available(m)]
        models_to_try = available_models
        if not models_to_try:
            logger.warning("[OpenRouterProvider] All candidate OpenRouter vision models are unavailable or in cooldown.")
            raise RuntimeError("All candidate OpenRouter vision models are unavailable or in cooldown.")

        # Convert PIL Image to base64 Data URL
        buffered = io.BytesIO()
        if hasattr(image_data, "mode") and image_data.mode in ("RGBA", "P"):
            image_data = image_data.convert("RGB")
        image_data.save(buffered, format="JPEG")
        img_str = base64.b64encode(buffered.getvalue()).decode("utf-8")
        data_url = f"data:image/jpeg;base64,{img_str}"

        last_exc = None
        for i, model_name in enumerate(models_to_try):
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
            try:
                response = requests.post(url, headers=headers, json=payload, timeout=kwargs.get("timeout", (4.0, 15.0)))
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
            except requests.exceptions.HTTPError as http_err:
                last_exc = http_err
                status_code = getattr(http_err.response, "status_code", None)
                if status_code in (402, 429):
                    logger.warning(
                        f"[OpenRouterProvider] OpenRouter Vision returned HTTP {status_code} ({model_name}). "
                        "Aborting model cycle to trigger provider cooldown immediately."
                    )
                    raise http_err
                if status_code == 404:
                    mark_model_unavailable(model_name, reason="HTTP 404 Not Found")
                    logger.warning(
                        f"[OpenRouterProvider] Vision model '{model_name}' returned HTTP 404 Not Found. "
                        f"Marked as unavailable for this session."
                    )
                    if i < len(models_to_try) - 1:
                        logger.info(f"[OpenRouterProvider] Cascading to next fallback vision model '{models_to_try[i + 1]}'...")
                        continue
                    raise http_err
                raise
            except Exception as exc:
                last_exc = exc
                if i < len(models_to_try) - 1:
                    logger.warning(
                        f"[OpenRouterProvider] Vision model '{model_name}' failed: {exc}. "
                        f"Trying next fallback model '{models_to_try[i + 1]}'..."
                    )
                    continue
                raise

        raise last_exc or RuntimeError("All OpenRouter vision models failed.")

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
        return DEFAULT_FREE_CHAT_MODELS
