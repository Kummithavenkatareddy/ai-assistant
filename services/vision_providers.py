import base64
import io
import json
import os
from typing import Optional, Dict, Any
from PIL import Image
import requests
from logs.logger import logger

# ---------------------------------------------------------------------------
# Intent-specific prompt templates
# ---------------------------------------------------------------------------

_INTENT_PROMPTS = {
    "describe_screen": (
        "You are analyzing a screenshot of the user's screen. "
        "Provide a detailed, natural-language description of everything visible. "
        "Mention the application name, layout, key UI elements, and any notable content. "
        "Write as if you are describing the screen to someone who cannot see it. "
        "Be conversational and thorough."
    ),
    "screen_summary": (
        "You are analyzing a screenshot of the user's screen. "
        "Provide a concise summary (2-3 sentences) of what the user is currently viewing. "
        "Focus on the main content, the application being used, and the primary activity. "
        "Be brief but informative."
    ),
    "screen_error_analysis": (
        "You are analyzing a screenshot of the user's screen. "
        "Focus EXCLUSIVELY on any errors, warnings, exceptions, stack traces, or failure messages visible. "
        "Identify the error type, the likely cause, and suggest a fix or next step. "
        "If no errors are visible, say so clearly."
    ),
}


def get_prompt_for_intent(intent_type: str, user_question: str) -> str:
    """
    Returns a combined prompt (system instruction + user question) tailored
    to the specific vision intent type.

    For 'describe_screen', 'screen_summary', and 'screen_error_analysis',
    a specialized instruction is prepended. For all other intents (including
    the generic 'screen_analyze'), the default VISION_SYSTEM_INSTRUCTION is used.
    """
    if intent_type in _INTENT_PROMPTS:
        instruction = _INTENT_PROMPTS[intent_type]
        return f"{instruction}\n\nUser question: {user_question}"
    # Default: structured JSON analysis prompt
    return f"{VISION_SYSTEM_INSTRUCTION}\n\nQuestion about screen: {user_question}"

VISION_SYSTEM_INSTRUCTION = """
Analyze the provided screenshot of the user's screen.
You must return a single, valid JSON object containing screen details.
Do not include any explanation, no markdown fences, no extra text. Just the JSON object.

The output JSON must follow this exact schema:
{
  "application": "Name of the foreground or primary application visible (e.g. Visual Studio Code, Chrome, etc.)",
  "screen_type": "The type of content (e.g. code_editor, web_browser, terminal, desktop, settings, video_player)",
  "visible_elements": ["List of key visible elements/components seen on the screen"],
  "important_text": ["Extract any important texts, headers, titles, or messages"],
  "errors": ["Extract any error messages, stack trace logs, compilation failures, warning alerts, or broken elements. If none, keep empty."],
  "recommended_actions": ["Provide 1-3 recommended actions Buddy can take or suggest to the user to help them."]
}
"""

class VisionProvider:
    """Base class for screen vision providers."""
    def analyze(self, image: Image.Image, prompt: str) -> str:
        """Sends the image and prompt to the provider model and returns the raw response text."""
        raise NotImplementedError("Subclasses must implement analyze()")

class GeminiVisionProvider(VisionProvider):
    """Gemini Vision provider using google-genai SDK via AI Gateway."""
    
    def analyze(self, image: Image.Image, prompt: str) -> str:
        logger.info("[GeminiVisionProvider] Querying Gemini Vision API via Gateway...")
        import ai
        full_prompt = f"{VISION_SYSTEM_INSTRUCTION}\n\nQuestion about screen: {prompt}"
        res = ai.generate_vision(
            prompt=full_prompt,
            image_data=image,
            provider="gemini",
            response_mime_type="application/json"
        )
        return res["text"]

class OpenAIVisionProvider(VisionProvider):
    """OpenAI Vision provider using HTTP requests via AI Gateway."""
    
    def __init__(self, api_key: Optional[str] = None, model: str = "gpt-4o-mini"):
        self.api_key = api_key or os.getenv("OPENAI_API_KEY")
        self.model = model

    def analyze(self, image: Image.Image, prompt: str) -> str:
        logger.info(f"[OpenAIVisionProvider] Querying OpenAI API via Gateway model={self.model}...")
        import ai
        full_prompt = f"{VISION_SYSTEM_INSTRUCTION}\n\nQuestion about screen: {prompt}"
        res = ai.generate_vision(
            prompt=full_prompt,
            image_data=image,
            model=self.model,
            provider="openrouter"
        )
        return res["text"]

class LocalVisionProvider(VisionProvider):
    """Local Vision provider querying Ollama multimodal model via AI Gateway."""
    
    def __init__(self, model_name: str = "llava:latest", base_url: str = "http://localhost:11434"):
        self.model_name = model_name
        self.base_url = base_url

    def analyze(self, image: Image.Image, prompt: str) -> str:
        logger.info(f"[LocalVisionProvider] Querying Ollama multimodal model via Gateway model={self.model_name}...")
        import ai
        full_prompt = f"{VISION_SYSTEM_INSTRUCTION}\n\nQuestion about screen: {prompt}"
        res = ai.generate_vision(
            prompt=full_prompt,
            image_data=image,
            model=self.model_name,
            provider="ollama"
        )
        return res["text"]
