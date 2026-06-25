import json
import os
from typing import Optional

from google import genai
from google.genai import types
from dotenv import load_dotenv
from PIL.Image import Image

from logs.logger import logger

load_dotenv()

# ---------------------------------------------------------------------------
# System prompt – instructs Gemini to return structured JSON only
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = """
You are an AI assistant that converts user voice commands into structured JSON actions.

You must ONLY respond with a single valid JSON object. No markdown, no explanation, no extra text.

Supported actions and their schemas:

1. Open an application:
   {"action": "open_app", "target": "<app_name>"}
   Example targets: "chrome", "vscode", "notepad", "calculator", "spotify", "file_explorer"

2. Close an application:
   {"action": "close_app", "target": "<app_name>"}

3. Open a website in the browser:
   {"action": "browser_open", "url": "<site_name_or_full_url>"}
   Example urls: "youtube", "github", "google", "https://openai.com"

4. Search in the browser:
   {"action": "browser_search", "engine": "<engine>", "query": "<search_query>"}
   Example engines: "google", "youtube", "bing", "github"

5. Send a WhatsApp message:
   {"action": "whatsapp_send", "contact": "<contact_name>", "message": "<message_body>"}
   Example: {"action": "whatsapp_send", "contact": "Rahul", "message": "I'll be late by 10 minutes."}

6. Store a memory / fact:
   {"action": "memory_store", "category": "<contact|preference|shortcut>", "key": "<subject>", "value": "<information>"}
   Examples:
     {"action": "memory_store", "category": "contact", "key": "Rahul", "value": "class representative"}
     {"action": "memory_store", "category": "shortcut", "key": "DBMS notes folder", "value": "C:\\Notes\\DBMS"}
     {"action": "memory_store", "category": "preference", "key": "theme", "value": "dark"}

7. Recall a memory:
   {"action": "memory_recall", "query": "<what to look up>"}
   Examples:
     {"action": "memory_recall", "query": "Rahul"}
     {"action": "memory_recall", "query": "DBMS notes"}

8. Forget / delete a memory:
   {"action": "memory_forget", "category": "<contact|preference|shortcut>", "key": "<subject>"}

9. Execute a terminal command:
   {"action": "terminal_run", "command": "<command_to_run>"}
   Examples:
     {"action": "terminal_run", "command": "git push"}
     {"action": "terminal_run", "command": "dir"}
     {"action": "terminal_run", "command": "npm run build"}

10. Analyze the screen (general structured analysis):
    {"action": "screen_analyze", "question": "<what the user wants to know>"}
    Examples:
      {"action": "screen_analyze", "question": "What is on my screen?"}
      {"action": "screen_analyze", "question": "Read the error message."}

11. Describe the screen (detailed description):
    {"action": "describe_screen", "question": "<what to describe>"}
    Use when the user asks to describe, see, or look at their screen.
    Examples:
      {"action": "describe_screen", "question": "Describe everything visible on my screen."}
      {"action": "describe_screen", "question": "What am I looking at?"}

12. Summarize the screen (concise summary):
    {"action": "screen_summary", "question": "<what to summarize>"}
    Use when the user asks for a summary or explanation of the current page/screen.
    Examples:
      {"action": "screen_summary", "question": "Summarize this page."}
      {"action": "screen_summary", "question": "Explain what I'm viewing."}

13. Screen error analysis (error-focused):
    {"action": "screen_error_analysis", "question": "<what error to analyze>"}
    Use when the user asks about errors, warnings, or what went wrong.
    Examples:
      {"action": "screen_error_analysis", "question": "What error is shown?"}
      {"action": "screen_error_analysis", "question": "Explain this error."}

14. Unknown / unsupported command:
    {"action": "unknown", "reason": "<brief reason>"}

Rules:
- Use "browser_open" when the user says "open YouTube", "go to GitHub", or "open <website>".
- Use "browser_search" when the user says "search <engine> for <query>".
- Use "open_app" only for desktop applications (not websites).
- Normalize app names to lowercase (e.g. "Google Chrome" → "chrome", "Visual Studio Code" → "vscode").
- Normalize site names to lowercase (e.g. "YouTube" → "youtube", "GitHub" → "github").
- Use "describe_screen" for requests like "describe my screen", "what am I looking at", "what do you see".
- Use "screen_summary" for requests like "summarize this page", "explain this screen".
- Use "screen_error_analysis" for requests like "what error is this", "explain this error", "what went wrong".
- Use "screen_analyze" for general screen analysis requests.
- If the command is unclear, return the "unknown" action.
- Never include any text outside the JSON object.
""".strip()


class AIUnavailableException(Exception):
    """Exception raised when all Gemini models in the fallback chain fail."""
    pass


def _init_client() -> Optional[genai.Client]:
    """Initialize and return the Gemini client, or None on failure."""
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        logger.error("GEMINI_API_KEY not found in .env file.")
        return None
    try:
        client = genai.Client(api_key=api_key)
        logger.info("Gemini client initialized")
        return client
    except Exception as exc:
        logger.error(f"Failed to initialize Gemini client: {exc}")
        return None


MODELS = ["gemini-3.1-flash-lite", "gemini-2.5-flash", "gemini-2.0-flash-lite", "gemini-2.0-flash"]
_client: Optional[genai.Client] = _init_client()


def ask_gemini(user_text: str) -> Optional[dict]:
    """
    Send a natural-language command to Gemini and return the parsed JSON dict.
    Tries the fallback model chain if quota limit or API failures occur.

    Args:
        user_text: The transcribed user voice command.

    Returns:
        A dict parsed from Gemini's JSON response, or None if parsing fails.
    """
    if _client is None:
        logger.error("Gemini client not initialized. Cannot process command.")
        raise AIUnavailableException("Gemini client is not initialized.")

    context = ""
    try:
        from ws.server import assistant
        if assistant and getattr(assistant, "conversation_mode", False):
            from core.llm_router import _get_conversation_context, _get_working_memory_context
            context = _get_working_memory_context(user_text) + _get_conversation_context()
    except Exception as e:
        logger.warning(f"Error checking assistant conversation mode for Gemini: {e}")

    # Inject screen context if available
    screen_context = ""
    try:
        from services.vision_manager import VisionManager
        ctx = VisionManager.get_screen_context()
        if ctx:
            screen_context = (
                f"Current Screen Context:\n"
                f"Application: {ctx['application']}\n"
                f"Summary: {ctx['summary']}\n"
                f"Last Analyzed: {ctx['timestamp']}\n\n"
            )
    except Exception:
        pass

    full_prompt = f"{screen_context}{context}Convert the following user input: {user_text}" if (context or screen_context) else user_text
    logger.info(f"[Gemini] Prompt: {full_prompt!r}")

    for i, model_name in enumerate(MODELS):
        try:
            response = _client.models.generate_content(
                model=model_name,
                contents=full_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    temperature=0.1,   # low temperature for deterministic JSON output
                ),
            )
            raw = response.text.strip()
            logger.info(f"[Gemini] Raw response: {raw!r}")
            return _parse_response(raw)
        except Exception as exc:
            # Check if this is a quota / rate limit error
            is_quota = False
            from google.genai.errors import APIError
            if isinstance(exc, APIError):
                if exc.code == 429 or exc.code == 403:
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
                logger.warning(f"[Gemini] Quota exceeded for {model_name}")
            else:
                logger.warning(f"[Gemini] API failure with {model_name}: {exc}")

            if i < len(MODELS) - 1:
                next_model = MODELS[i + 1]
                logger.info(f"[Gemini] Switching to {next_model}")
                continue
            else:
                logger.error("[Gemini] Fallback chain exhausted. All models failed.")
                raise AIUnavailableException("All Gemini models failed in the fallback chain.") from exc


def analyze_image(prompt: str, image: Image) -> str:
    """
    Send an image and a prompt to Gemini and return the textual analysis.
    Tries the fallback model chain if API failures occur.
    """
    if _client is None:
        logger.error("Gemini client not initialized. Cannot process image.")
        return "Gemini client is not initialized."

    for i, model_name in enumerate(MODELS):
        try:
            response = _client.models.generate_content(
                model=model_name,
                contents=[prompt, image],
                config=types.GenerateContentConfig(
                    temperature=0.3,
                ),
            )
            return response.text.strip()
        except Exception as exc:
            logger.warning(f"[Gemini] Vision API failure with {model_name}: {exc}")
            if i < len(MODELS) - 1:
                next_model = MODELS[i + 1]
                logger.info(f"[Gemini] Switching to {next_model}")
                continue
            else:
                logger.error("[Gemini] Fallback chain exhausted for vision task.")
                return "I had trouble analyzing the image. All Gemini models failed."


def _parse_response(raw: str) -> Optional[dict]:
    """
    Parse and validate the raw Gemini response string into a dict.

    Strips markdown code fences if present, then validates JSON structure.
    Returns None and logs an error if the response is malformed.
    """
    # Strip markdown code fences (```json ... ```) if Gemini adds them
    if raw.startswith("```"):
        lines = raw.splitlines()
        raw = "\n".join(lines[1:-1]) if len(lines) > 2 else raw

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        logger.error(f"[Gemini] Malformed JSON response: {exc} | raw={raw!r}")
        return None

    if not isinstance(data, dict):
        logger.error(f"[Gemini] Response is not a JSON object: {data!r}")
        return None

    if "action" not in data:
        logger.error(f"[Gemini] Response missing required 'action' key: {data!r}")
        return None

    return data
