import os
import json
from typing import Optional, Dict, Any, List
from logs.logger import logger
from ai.providers.base import BaseProvider
from core.exceptions import LocalInferenceError

class LocalProvider(BaseProvider):
    """
    Offline-first Local AI Provider powered by in-process OpenVINO LocalModelEngine.
    """

    def chat(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        temperature: float = 0.1,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        from core.local_model_engine import get_local_model_engine
        engine = get_local_model_engine()
        
        tier = (kwargs.get("tier") or "").lower().strip()
        requested_model = (model or "").lower().strip()

        # Route to heavy local tier if explicitly requested by tier or model name
        if tier == "heavy" or "vl" in requested_model or "qwen2.5" in requested_model:
            logger.info(f"[LocalProvider] Routing chat to HEAVY_LOCAL ({engine.heavy_runtime.model_name})...")
            try:
                plan_text = engine.generate_plan(prompt, system_prompt=system_instruction or "You are an AI assistant.")
                return {
                    "text": plan_text,
                    "model": f"local:{engine.heavy_runtime.model_name}",
                    "tier": "HEAVY_LOCAL",
                    "usage": {
                        "prompt_tokens": len(prompt) // 4,
                        "completion_tokens": len(plan_text) // 4,
                        "total_tokens": (len(prompt) + len(plan_text)) // 4
                    }
                }
            except Exception as heavy_exc:
                logger.warning(f"[LocalProvider] Heavy LocalModelEngine chat failed: {heavy_exc}")
                raise LocalInferenceError(f"Heavy local chat failed: {heavy_exc}") from heavy_exc

        # Default for chat / classification: Tier 1 FAST LOCAL (Qwen3-1.7B-int4-ov)
        logger.info(f"[LocalProvider] Routing chat to FAST_LOCAL ({engine.fast_runtime.model_name})...")
        try:
            resp_text = engine.generate_fast(prompt, system_prompt=system_instruction or "You are an AI assistant.")
            return {
                "text": resp_text,
                "model": f"local:{engine.fast_runtime.model_name}",
                "tier": "FAST_LOCAL",
                "usage": {
                    "prompt_tokens": len(prompt) // 4,
                    "completion_tokens": len(resp_text) // 4,
                    "total_tokens": (len(prompt) + len(resp_text)) // 4
                }
            }
        except Exception as fast_exc:
            logger.warning(f"[LocalProvider] Fast LocalModelEngine chat failed: {fast_exc}")
            raise LocalInferenceError(f"Fast local chat failed: {fast_exc}") from fast_exc

    def vision(
        self,
        prompt: str,
        image_data: Any,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        from core.local_model_engine import get_local_model_engine
        engine = get_local_model_engine()
        logger.info(f"[LocalProvider] Routing vision to HEAVY_LOCAL ({engine.heavy_runtime.model_name})...")
        try:
            res_dict = engine.analyze_image(image_data, prompt)
            text_out = json.dumps(res_dict)
            return {
                "text": text_out,
                "model": f"local-vl:{engine.heavy_runtime.model_name}",
                "tier": "HEAVY_LOCAL",
                "usage": {"prompt_tokens": 100, "completion_tokens": 100, "total_tokens": 200}
            }
        except Exception as local_exc:
            logger.warning(f"[LocalProvider] LocalModelEngine vision failed: {local_exc}")
            raise LocalInferenceError(f"Local provider vision failed: {local_exc}") from local_exc

    def embeddings(
        self,
        text: str,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        raise NotImplementedError("Local embeddings not implemented; cascading to cloud embeddings.")

    def health(self) -> bool:
        try:
            from core.local_model_engine import get_local_model_engine
            engine = get_local_model_engine()
            return engine.fast_runtime.is_available or engine.heavy_runtime.is_available
        except Exception:
            return False

    def available_models(self) -> List[str]:
        return ["Qwen3-1.7B-int4-ov", "Qwen2.5-VL-7B-int4"]


