"""
Gemini Vision provider for the Neural Vision subsystem.

Uses the existing AI Gateway's generate_vision() for all calls,
routing through google-genai SDK under the hood.
"""

import json
from typing import List
from PIL import Image
from logs.logger import logger
from providers.vision.base_provider import VisionProviderBase
from contracts.vision import DetectedElement, BoundingBox


# ── System prompts ──────────────────────────────────────────────────────────

SCENE_ANALYSIS_PROMPT = """\
Analyze the provided screenshot of the user's desktop.
Return a single valid JSON object with NO markdown fences and NO extra text.

Schema:
{
  "application": "Name of the foreground application",
  "screen_type": "Type of content (e.g. code_editor, web_browser, terminal, desktop, settings, video_player)",
  "summary": "A concise 1-2 sentence natural-language description of what the user is currently viewing",
  "visible_elements": [
    {
      "type": "button|text|icon|image|input|link|tab|menu|other",
      "label": "Human-readable label",
      "confidence": 0.95,
      "bounding_box": {"x": 0, "y": 0, "width": 0, "height": 0},
      "text": "Visible text content if any"
    }
  ],
  "important_text": ["Extract key visible text strings, headers, titles, error messages"],
  "errors": ["Any error messages or warnings visible. Empty list if none."],
  "ocr_text": "Full OCR text of anything readable on screen"
}
"""

VISUAL_QA_PROMPT = """\
You are a desktop assistant with visual perception. The user is asking a question about what is currently on their screen.
Answer the question directly and naturally, as if you can see the screen. Be concise and helpful.
"""

FIND_ELEMENT_PROMPT = """\
You are analyzing a screenshot to locate specific UI elements.
Return a JSON array of matching elements. Each element must have:
{
  "type": "button|text|icon|image|input|link|tab|menu|other",
  "label": "Human-readable label",
  "confidence": 0.95,
  "bounding_box": {"x": 0, "y": 0, "width": 0, "height": 0},
  "text": "Visible text content if any"
}

Return ONLY the JSON array. No markdown fences. No extra text.
If no matching elements are found, return an empty array: []
"""


class GeminiVisionProvider(VisionProviderBase):
    """Gemini vision provider using the AI Gateway."""

    def analyze(self, image: Image.Image, prompt: str) -> str:
        """Full scene analysis — returns raw JSON string."""
        import providers.llm as ai
        full_prompt = f"{SCENE_ANALYSIS_PROMPT}\n\nAdditional context: {prompt}"
        logger.info("[GeminiVisionProvider] Sending scene analysis request...")
        res = ai.generate_vision(
            prompt=full_prompt,
            image_data=image,
            provider="gemini",
            response_mime_type="application/json",
        )
        return res["text"]

    def answer(self, question: str, image: Image.Image) -> str:
        """Free-form visual QA — returns natural language string."""
        import providers.llm as ai
        full_prompt = f"{VISUAL_QA_PROMPT}\n\nUser question: {question}"
        logger.info(f"[GeminiVisionProvider] Answering visual question: {question[:80]}...")
        res = ai.generate_vision(
            prompt=full_prompt,
            image_data=image,
            provider="gemini",
        )
        return res["text"]

    def find_element(self, image: Image.Image, query: str) -> List[DetectedElement]:
        """Locate UI elements matching the query — returns structured list."""
        import providers.llm as ai
        full_prompt = f"{FIND_ELEMENT_PROMPT}\n\nFind all elements matching: {query}"
        logger.info(f"[GeminiVisionProvider] Finding elements: {query[:80]}...")
        res = ai.generate_vision(
            prompt=full_prompt,
            image_data=image,
            provider="gemini",
            response_mime_type="application/json",
        )
        return _parse_elements_response(res["text"])


def _parse_elements_response(raw_text: str) -> List[DetectedElement]:
    """Parses a JSON array of element dicts into DetectedElement objects."""
    text = raw_text.strip()
    # Strip markdown fences if present
    if text.startswith("```"):
        lines = text.splitlines()
        end_idx = len(lines) - 1
        for i in range(len(lines) - 1, 0, -1):
            if lines[i].strip() == "```":
                end_idx = i
                break
        text = "\n".join(lines[1:end_idx])
    text = text.strip()

    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        logger.warning(f"[GeminiVisionProvider] Failed to parse elements JSON: {e}")
        return []

    if isinstance(data, dict):
        # Sometimes the model wraps the array in a dict
        data = data.get("elements", data.get("results", []))

    if not isinstance(data, list):
        logger.warning(f"[GeminiVisionProvider] Expected list, got {type(data).__name__}")
        return []

    elements = []
    for item in data:
        if not isinstance(item, dict):
            continue
        elements.append(DetectedElement.from_dict(item))
    return elements
