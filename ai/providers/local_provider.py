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
        logger.info(f"[LocalProvider] Attempting in-process LocalModelEngine (profile: {engine.profile_name})...")
        try:
            plan_text = engine.generate_plan(prompt, system_prompt=system_instruction or "You are an AI assistant.")
            return {
                "text": plan_text,
                "model": f"local:{engine.profile_name}",
                "usage": {
                    "prompt_tokens": len(prompt) // 4,
                    "completion_tokens": len(plan_text) // 4,
                    "total_tokens": (len(prompt) + len(plan_text)) // 4
                }
            }
        except Exception as local_exc:
            logger.warning(f"[LocalProvider] LocalModelEngine chat failed: {local_exc}")
            raise LocalInferenceError(f"Local provider chat failed: {local_exc}") from local_exc

    def vision(
        self,
        prompt: str,
        image_data: Any,
        model: Optional[str] = None,
        **kwargs
    ) -> Dict[str, Any]:
        from core.local_model_engine import get_local_model_engine
        engine = get_local_model_engine()
        logger.info(f"[LocalProvider] Attempting in-process LocalModelEngine Vision (profile: {engine.profile_name})...")
        try:
            res_dict = engine.analyze_image(image_data, prompt)
            text_out = json.dumps(res_dict)
            return {
                "text": text_out,
                "model": f"local-vl:{engine.profile_name}",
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
            return engine._is_local_available
        except Exception:
            return False

    def available_models(self) -> List[str]:
        return ["Qwen2.5-14B-Instruct-int4", "Qwen2.5-7B-Instruct-int4", "Qwen2.5-VL-7B-int4", "Qwen2.5-VL-3B-Instruct-int4"]

