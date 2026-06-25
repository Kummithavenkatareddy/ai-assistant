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
    """Gemini Vision provider using google-genai SDK."""
    
    def analyze(self, image: Image.Image, prompt: str) -> str:
        logger.info("[GeminiVisionProvider] Querying Gemini Vision API...")
        # Resolve client from brain.gemini_client
        from brain.gemini_client import _client, MODELS
        from google.genai import types
        
        if _client is None:
            raise ValueError("Gemini client is not initialized or GEMINI_API_KEY is missing.")

        full_prompt = f"{VISION_SYSTEM_INSTRUCTION}\n\nQuestion about screen: {prompt}"
        
        # Ensure image is in RGB format for Gemini API
        if image.mode in ("RGBA", "P"):
            image = image.convert("RGB")

        for i, model_name in enumerate(MODELS):
            try:
                response = _client.models.generate_content(
                    model=model_name,
                    contents=[full_prompt, image],
                    config=types.GenerateContentConfig(
                        temperature=0.2,
                        response_mime_type="application/json"
                    )
                )
                raw = response.text.strip()
                if raw:
                    return raw
            except Exception as e:
                logger.warning(f"[GeminiVisionProvider] Failed with model {model_name}: {e}")
                if i == len(MODELS) - 1:
                    raise e
        raise ValueError("All Gemini Vision models failed in the fallback chain.")

class OpenAIVisionProvider(VisionProvider):
    """OpenAI Vision provider using HTTP requests (e.g. gpt-4o-mini)."""
    
    def __init__(self, api_key: Optional[str] = None, model: str = "gpt-4o-mini"):
        self.api_key = api_key or os.getenv("OPENAI_API_KEY")
        self.model = model

    def analyze(self, image: Image.Image, prompt: str) -> str:
        logger.info(f"[OpenAIVisionProvider] Querying OpenAI API model={self.model}...")
        if not self.api_key:
            raise ValueError("OPENAI_API_KEY is not set in environment.")

        # Convert PIL Image to base64 JPEG
        buffered = io.BytesIO()
        if image.mode in ("RGBA", "P"):
            image = image.convert("RGB")
        image.save(buffered, format="JPEG")
        img_str = base64.b64encode(buffered.getvalue()).decode("utf-8")
        data_url = f"data:image/jpeg;base64,{img_str}"

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}"
        }

        full_prompt = f"{VISION_SYSTEM_INSTRUCTION}\n\nQuestion about screen: {prompt}"

        payload = {
            "model": self.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": full_prompt},
                        {
                            "type": "image_url",
                            "image_url": {
                                "url": data_url
                            }
                        }
                    ]
                }
            ],
            "response_format": {"type": "json_object"},
            "temperature": 0.2
        }

        response = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers=headers,
            json=payload,
            timeout=30
        )
        
        if response.status_code != 200:
            raise ValueError(f"OpenAI API request failed: status={response.status_code} response={response.text}")

        res_data = response.json()
        choice_text = res_data["choices"][0]["message"]["content"]
        return choice_text.strip()

class LocalVisionProvider(VisionProvider):
    """Local Vision provider querying Ollama multimodal model (e.g. llava)."""
    
    def __init__(self, model_name: str = "llava:latest", base_url: str = "http://localhost:11434"):
        self.model_name = model_name
        self.base_url = base_url

    def analyze(self, image: Image.Image, prompt: str) -> str:
        logger.info(f"[LocalVisionProvider] Querying Ollama endpoint model={self.model_name}...")
        
        # Convert PIL Image to base64 JPEG (raw, no mime type prefix)
        buffered = io.BytesIO()
        if image.mode in ("RGBA", "P"):
            image = image.convert("RGB")
        image.save(buffered, format="JPEG")
        img_str = base64.b64encode(buffered.getvalue()).decode("utf-8")

        full_prompt = f"{VISION_SYSTEM_INSTRUCTION}\n\nQuestion about screen: {prompt}"

        payload = {
            "model": self.model_name,
            "messages": [
                {
                    "role": "user",
                    "content": full_prompt,
                    "images": [img_str]
                }
            ],
            "stream": False,
            "options": {
                "temperature": 0.2
            }
        }

        response = requests.post(
            f"{self.base_url}/api/chat",
            json=payload,
            timeout=45
        )

        if response.status_code != 200:
            raise ValueError(f"Ollama local multimodal API request failed: status={response.status_code} response={response.text}")

        res_data = response.json()
        choice_text = res_data["message"]["content"]
        return choice_text.strip()
