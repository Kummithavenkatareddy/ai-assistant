import os
from typing import Optional, Dict, Any, List
from PIL import Image
from logs.logger import logger
from providers.llm.base import BaseProvider

# Guarded top-level import to prevent Python 3.14 cyclic GC access violation during lazy loading
try:
    import gc
    _gc_active = gc.isenabled()
    if _gc_active:
        gc.disable()
    from google import genai
    from google.genai import types
    from google.genai.errors import APIError
    if _gc_active:
        gc.enable()
except Exception as _import_exc:
    genai = None
    types = None
    APIError = Exception


class GeminiProvider(BaseProvider):
    def __init__(self) -> None:
        self.models = ["gemini-3.1-flash-lite", "gemini-2.5-flash", "gemini-2.0-flash-lite", "gemini-2.0-flash"]
        self.client = None
        self._init_client()

    def _init_client(self) -> None:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            logger.error("[GeminiProvider] GEMINI_API_KEY not found in environment.")
            return
        clean_key = api_key.strip().strip('"').strip("'")
        if not clean_key:
            logger.error("[GeminiProvider] Cleaned GEMINI_API_KEY is empty.")
            return
        try:
            if genai is None:
                raise RuntimeError("google-genai SDK not available or failed to import.")
            self.client = genai.Client(api_key=clean_key)
            logger.info("[GeminiProvider] client initialized successfully.")
        except Exception as exc:
            logger.error(f"[GeminiProvider] Failed to initialize client: {exc}")

    def chat(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        temperature: float = 0.1,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        if not self.client:
            raise RuntimeError("Gemini client is not initialized. Check GEMINI_API_KEY.")

        # Determine which model(s) to use
        models_to_try = [model] if model else self.models

        last_error = None
        for i, model_name in enumerate(models_to_try):
            try:
                config = types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    temperature=temperature,
                )
                
                # Merge additional kwargs if they match GenerateContentConfig parameters
                for k, v in kwargs.items():
                    if hasattr(config, k):
                        setattr(config, k, v)

                response = self.client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=config,
                )

                text = response.text or ""
                # Safely extract usage metadata
                usage = {
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0
                }
                if getattr(response, "usage_metadata", None):
                    usage["prompt_tokens"] = getattr(response.usage_metadata, "prompt_token_count", 0) or 0
                    usage["completion_tokens"] = getattr(response.usage_metadata, "candidates_token_count", 0) or 0
                    usage["total_tokens"] = getattr(response.usage_metadata, "total_token_count", 0) or 0

                return {
                    "text": text.strip(),
                    "model": model_name,
                    "usage": usage
                }

            except Exception as exc:
                # Quota or retry check
                is_quota = False
                if isinstance(exc, APIError):
                    if exc.code in (403, 429):
                        is_quota = True
                    else:
                        msg = str(exc).upper()
                        if "RESOURCE_EXHAUSTED" in msg or "RATE LIMIT" in msg or "QUOTA" in msg:
                            is_quota = True
                else:
                    msg = str(exc).upper()
                    if "RESOURCE_EXHAUSTED" in msg or "RATE LIMIT" in msg or "QUOTA" in msg or "429" in msg:
                        is_quota = True

                if is_quota:
                    logger.warning(f"[GeminiProvider] Quota exceeded for {model_name}")
                else:
                    logger.warning(f"[GeminiProvider] API failure with {model_name}: {exc}")

                last_error = exc
                if i < len(models_to_try) - 1:
                    logger.info(f"[GeminiProvider] Switching to next fallback model: {models_to_try[i+1]}")
                    continue

        # If all fail
        logger.error("[GeminiProvider] All models failed in fallback chain.")
        raise last_error or RuntimeError("Gemini fallback chain exhausted.")

    def vision(
        self,
        prompt: str,
        image_data: Any,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        if not self.client:
            raise RuntimeError("Gemini client is not initialized. Check GEMINI_API_KEY.")

        # Ensure image is in RGB format for Gemini API
        if hasattr(image_data, "mode") and image_data.mode in ("RGBA", "P"):
            image_data = image_data.convert("RGB")

        models_to_try = [model] if model else self.models

        last_error = None
        for i, model_name in enumerate(models_to_try):
            try:
                config = types.GenerateContentConfig(
                    temperature=kwargs.get("temperature", 0.2),
                )
                if "response_mime_type" in kwargs:
                    config.response_mime_type = kwargs["response_mime_type"]
                
                response = self.client.models.generate_content(
                    model=model_name,
                    contents=[prompt, image_data],
                    config=config,
                )

                text = response.text or ""
                usage = {
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0
                }
                if getattr(response, "usage_metadata", None):
                    usage["prompt_tokens"] = getattr(response.usage_metadata, "prompt_token_count", 0) or 0
                    usage["completion_tokens"] = getattr(response.usage_metadata, "candidates_token_count", 0) or 0
                    usage["total_tokens"] = getattr(response.usage_metadata, "total_token_count", 0) or 0

                return {
                    "text": text.strip(),
                    "model": model_name,
                    "usage": usage
                }

            except Exception as exc:
                logger.warning(f"[GeminiProvider] Vision API failure with {model_name}: {exc}")
                last_error = exc
                if i < len(models_to_try) - 1:
                    continue

        logger.error("[GeminiProvider] All models failed for vision fallback chain.")
        raise last_error or RuntimeError("Gemini vision fallback chain exhausted.")

    def embeddings(
        self,
        text: str,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        if not self.client:
            raise RuntimeError("Gemini client is not initialized. Check GEMINI_API_KEY.")

        model_name = model or os.getenv("EMBEDDING_MODEL") or "gemini-embedding-001"
        try:
            res = self.client.models.embed_content(
                model=model_name,
                contents=text
            )
            embedding = []
            if hasattr(res, "embeddings") and res.embeddings:
                embedding = res.embeddings[0].values
            elif hasattr(res, "embedding") and res.embedding:
                embedding = res.embedding.values

            return {
                "embedding": embedding,
                "model": model_name,
                "usage": {
                    "prompt_tokens": len(text) // 4,  # Rough estimate since not returned
                    "total_tokens": len(text) // 4
                }
            }
        except Exception as exc:
            logger.error(f"[GeminiProvider] Embedding generation failed: {exc}")
            raise exc

    def health(self) -> bool:
        if not self.client or types is None:
            return False
        try:
            # Check availability with a minimal query
            self.client.models.generate_content(
                model=self.models[0],
                contents="ping",
                config=types.GenerateContentConfig(max_output_tokens=1)
            )
            return True
        except Exception:
            return False

    def available_models(self) -> List[str]:
        return self.models
