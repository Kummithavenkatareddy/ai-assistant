"""
Vision module for capturing and understanding screen contents.
"""

from PIL import ImageGrab
from logs.logger import logger
from providers.llm.gemini_client import analyze_image

def understand_screen(prompt: str) -> str:
    """
    Capture the current screen and send it to Gemini Vision.
    
    Args:
        prompt: The user's question or instruction regarding the screen.
        
    Returns:
        A concise textual summary or answer from Gemini.
    """
    logger.info("[Vision] Capturing screen...")
    try:
        screenshot = ImageGrab.grab()
        logger.info(f"[Vision] Sending screen to Gemini with prompt: {prompt!r}")
        
        # We explicitly request a concise summary per the requirements
        full_prompt = f"Look at this screenshot and answer the following concisely: {prompt}"
        
        response_text = analyze_image(full_prompt, screenshot)
        return response_text
        
    except Exception as exc:
        logger.error(f"[Vision] Screen capture or analysis failed: {exc}")
        return "Sorry, I couldn't process the screen."
