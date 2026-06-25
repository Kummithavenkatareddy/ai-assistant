from typing import Dict, Any, Tuple
from logs.logger import logger
from brain.gemini_client import ask_gemini
from core.llm_providers.ollama_client import OllamaClient
import time

class GreetingEngine:
    def __init__(self) -> None:
        self.ollama_client = OllamaClient()

    def generate_greeting(self, context: Dict[str, Any]) -> Tuple[str, str, float]:
        """Generates a dynamic greeting using Ollama with fallback to Gemini."""
        prompt = f"""Generate a personalized greeting for the user based on this context:
- Time of Day: {context.get('time_of_day')}
- Day of Week: {context.get('day_of_week')}
- Active App: {context.get('active_app')}
- Foreground Window: {context.get('foreground_app')}
- Open IDEs: {context.get('running_ides')}
- Current Project: {context.get('current_project')}
- Recent Interactions: {context.get('recent_interactions')}
"""
        if context.get("session_summary"):
            sum_data = context["session_summary"]
            prompt += f"""
Previous Work Session Summary:
- Summary: {sum_data.get('summary_text')}
- Achievements: {sum_data.get('achievements')}
- Next Suggested Task: {sum_data.get('next_suggested_task')}
"""
        logger.info("[GreetingEngine] Generating greeting...")
        start_time = time.time()
        greeting = ""
        source = "unknown"

        # 1. Try local Ollama first
        try:
            logger.info("[GreetingEngine] Querying Ollama...")
            full_prompt = f"{GreetingEngine.SYSTEM_INSTRUCTION}\n\n{prompt}"
            raw = self.ollama_client.ask(full_prompt)
            if raw and raw.strip():
                greeting = raw.strip()
                source = "ollama"
        except Exception as e:
            logger.warning(f"[GreetingEngine] Ollama query failed: {e}. Falling back to Gemini.")

        # 2. Fallback to Gemini
        if not greeting:
            try:
                logger.info("[GreetingEngine] Querying Gemini fallback...")
                from brain.gemini_client import _client, MODELS
                from google.genai import types
                
                if _client:
                    response = _client.models.generate_content(
                        model=MODELS[0],
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            system_instruction=GreetingEngine.SYSTEM_INSTRUCTION,
                            temperature=0.7,
                        ),
                    )
                    if response and response.text:
                        greeting = response.text.strip()
                        source = "gemini"
            except Exception as e:
                logger.error(f"[GreetingEngine] Gemini query failed: {e}")

        # 3. Hardcoded Fallback (if both LLMs fail)
        if not greeting:
            source = "hardcoded_fallback"
            time_of_day = context.get('time_of_day', 'day')
            project = context.get('current_project', '')
            if project:
                greeting = f"Good {time_of_day} Reddy. I see we're in the {project} project directory. What's the mission?"
            else:
                greeting = f"Good {time_of_day} Reddy. Buddy is online and ready. What are we building today?"

        duration = time.time() - start_time
        # Clean formatting
        if greeting.startswith('"') and greeting.endswith('"'):
            greeting = greeting[1:-1]
        elif greeting.startswith("'") and greeting.endswith("'"):
            greeting = greeting[1:-1]

        logger.info(
            f"[GreetingEngine] Greeting Generated | Source: {source} | Duration: {duration:.2f}s | "
            f"Greeting: '{greeting}'"
        )
        return greeting, source, duration

GreetingEngine.SYSTEM_INSTRUCTION = """You are Buddy, a highly intelligent, personal desktop AI assistant.
Your goal is to greet the user dynamically based on the current context summary provided.

Rules:
1. Speak directly to the user, Reddy.
2. Be friendly, curious, and professional. Avoid robotic or standard assistant phrases.
3. NEVER say "Hello sir", "How can I help you", or similar generic templates.
4. Mention details from the context summary (like open apps, time of day, active project, or day of week) naturally to show session awareness.
5. If a 'Previous Work Session Summary' is provided, you MUST greet Reddy by recalling what was achieved last time and asking if he wants to continue with the next suggested task (e.g., 'Good evening Reddy. Last time we completed proactive suggestions. The next planned milestone was project memory. Would you like to continue?').
6. Keep your response brief, natural, and conversational (1-3 sentences maximum).
7. Return ONLY the plain text of your greeting. No markdown, no JSON, no quotes.
"""
