from typing import Dict, Any, Tuple
from logs.logger import logger
import time
import os

class GreetingEngine:
    SYSTEM_INSTRUCTION = """You are Sam, a highly intelligent, personal desktop AI assistant.
Your goal is to greet Reddy dynamically and energetically based on the current context summary provided.

Rules:
1. Speak directly to Reddy.
2. Be friendly, energetic, and natural. Keep it short (under 12 words).
3. Self-refer as Sam. Example: "Hey! Sam is online and ready. What are we working on?"
"""

    def __init__(self) -> None:
        try:
            from core.llm_providers.ollama_client import OllamaClient
            self.ollama_client = OllamaClient()
        except Exception:
            self.ollama_client = None

    def generate_greeting(self, context: Dict[str, Any]) -> Tuple[str, str, float]:
        """Generates dynamic greeting using AI Gateway / Provider with fast fallback to Sam greeting."""
        prompt = f"""Generate a personalized greeting for the user based on this context:
- Time of Day: {context.get('time_of_day')}
- Day of Week: {context.get('day_of_week')}
- Active App: {context.get('active_app')}
- Foreground Window: {context.get('foreground_app')}
- Open IDEs: {context.get('running_ides')}
- Current Project: {context.get('current_project')}
- Recent Interactions: {context.get('recent_interactions')}
"""
        start_time = time.time()
        greeting = ""
        source = "unknown"

        active_provider = os.getenv("AI_PROVIDER", "").lower().strip()
        if active_provider:
            try:
                import providers.llm as ai
                logger.info(f"[GreetingEngine] Querying Gateway provider: {active_provider}...")
                res = ai.generate_chat(
                    prompt=prompt,
                    system_instruction=GreetingEngine.SYSTEM_INSTRUCTION,
                    temperature=0.7,
                    provider=active_provider
                )
                if isinstance(res, dict) and res.get("text"):
                    greeting = res["text"]
                    source = active_provider
            except Exception as e:
                logger.debug(f"[GreetingEngine] AI greeting query skipped/failed: {e}")

        # Fallback to Gemini if active provider was not Gemini and failed
        if not greeting and active_provider != "gemini":
            try:
                import providers.llm as ai
                logger.info("[GreetingEngine] Querying fallback provider: gemini...")
                res = ai.generate_chat(
                    prompt=prompt,
                    system_instruction=GreetingEngine.SYSTEM_INSTRUCTION,
                    temperature=0.7,
                    provider="gemini"
                )
                if isinstance(res, dict) and res.get("text"):
                    greeting = res["text"]
                    source = "gemini"
            except Exception as e:
                logger.debug(f"[GreetingEngine] Gemini fallback failed: {e}")

        if not greeting:
            project = context.get('current_project', '') or context.get('active_project', '')
            if project and project != 'global':
                greeting = f"Hey! Sam is online and ready for {project}. What are we working on?"
            else:
                greeting = "Hey! Sam is online and ready. What are we working on?"
            source = "canonical_sam"

        duration = time.time() - start_time
        # Clean formatting
        if greeting.startswith('"') and greeting.endswith('"'):
            greeting = greeting[1:-1]
        elif greeting.startswith("'") and greeting.endswith("'"):
            greeting = greeting[1:-1]

        logger.info(f"[GreetingEngine] Greeting Selected: '{greeting}' (source: {source}, dur: {duration:.2f}s)")
        return greeting, source, duration
