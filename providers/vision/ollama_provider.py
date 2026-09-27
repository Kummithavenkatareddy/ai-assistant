"""
Ollama/LLaVA Vision provider for the Neural Vision subsystem.

Uses the AI Gateway's generate_vision() with provider="ollama"
to route to a locally running multimodal model.
"""

import json
from typing import List
from PIL import Image
from logs.logger import logger
from providers.vision.base_provider import VisionProviderBase
from contracts.vision import DetectedElement, BoundingBox


# ── System prompts (same structure, simpler phrasing for local models) ──────

SCENE_ANALYSIS_PROMPT = """\
Analyze this screenshot of a computer screen.
Return a JSON object with these fields:
- "application": name of the visible application
- "screen_type": type of content (e.g. code_editor, web_browser, terminal, desktop)
- "summary": 1-2 sentence description of what is on screen
- "visible_elements": array of objects with "type", "label", "confidence", "text"
- "important_text": array of key visible text strings
- "errors": array of any error messages visible (empty if none)
- "ocr_text": all readable text on screen

Return ONLY the JSON. No markdown fences.
"""

VISUAL_QA_PROMPT = """\
You can see the user's computer screen. Answer their question about what is visible.
Be concise and helpful.
"""

FIND_ELEMENT_PROMPT = """\
Look at this screenshot and find UI elements matching the user's query.
Return a JSON array of matching elements, each with: "type", "label", "confidence", "text".
Return ONLY the JSON array. No extra text.
If nothing matches, return: []
"""


class OllamaVisionProvider(VisionProviderBase):
    """Ollama/LLaVA vision provider using the AI Gateway."""

    def __init__(self, model_name: str = "llava:latest"):
        self.model_name = model_name

    def analyze(self, image: Image.Image, prompt: str) -> str:
        """Full scene analysis — returns raw JSON string."""
        import providers.llm as ai
        full_prompt = f"{SCENE_ANALYSIS_PROMPT}\n\nAdditional context: {prompt}"
        logger.info(f"[OllamaVisionProvider] Sending scene analysis via model={self.model_name}...")
        res = ai.generate_vision(
            prompt=full_prompt,
            image_data=image,
            model=self.model_name,
            provider="ollama",
        )
        return res["text"]

    def answer(self, question: str, image: Image.Image) -> str:
        """Free-form visual QA — returns natural language string."""
        import providers.llm as ai
        full_prompt = f"{VISUAL_QA_PROMPT}\n\nUser question: {question}"
        logger.info(f"[OllamaVisionProvider] Answering visual question via model={self.model_name}...")
        res = ai.generate_vision(
            prompt=full_prompt,
            image_data=image,
            model=self.model_name,
            provider="ollama",
        )
        return res["text"]

    def find_element(self, image: Image.Image, query: str) -> List[DetectedElement]:
        """Locate UI elements matching the query."""
        import providers.llm as ai
        full_prompt = f"{FIND_ELEMENT_PROMPT}\n\nFind all elements matching: {query}"
        logger.info(f"[OllamaVisionProvider] Finding elements via model={self.model_name}...")
        res = ai.generate_vision(
            prompt=full_prompt,
            image_data=image,
            model=self.model_name,
            provider="ollama",
        )
        return _parse_elements_response(res["text"])


def _parse_elements_response(raw_text: str) -> List[DetectedElement]:
    """Parses a JSON array of element dicts into DetectedElement objects."""
    text = raw_text.strip()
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
        logger.warning(f"[OllamaVisionProvider] Failed to parse elements JSON: {e}")
        return []

    if isinstance(data, dict):
        data = data.get("elements", data.get("results", []))

    if not isinstance(data, list):
        logger.warning(f"[OllamaVisionProvider] Expected list, got {type(data).__name__}")
        return []

    elements = []
    for item in data:
        if not isinstance(item, dict):
            continue
        elements.append(DetectedElement.from_dict(item))
    return elements
