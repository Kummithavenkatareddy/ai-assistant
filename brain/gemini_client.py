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

10. Analyze the screen:
    {"action": "screen_analyze", "question": "<what the user wants to know>"}
    Examples:
      {"action": "screen_analyze", "question": "What is on my screen?"}
      {"action": "screen_analyze", "question": "Read the error message."}
      {"action": "screen_analyze", "question": "Summarize this page."}

11. Unknown / unsupported command:
   {"action": "unknown", "reason": "<brief reason>"}

Rules:
- Use "browser_open" when the user says "open YouTube", "go to GitHub", or "open <website>".
- Use "browser_search" when the user says "search <engine> for <query>".
- Use "open_app" only for desktop applications (not websites).
- Normalize app names to lowercase (e.g. "Google Chrome" → "chrome", "Visual Studio Code" → "vscode").
- Normalize site names to lowercase (e.g. "YouTube" → "youtube", "GitHub" → "github").
- If the command is unclear, return the "unknown" action.
- Never include any text outside the JSON object.
""".strip()


def _init_client() -> Optional[genai.Client]:
    """Initialize and return the Gemini client, or None on failure."""
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        logger.error("GEMINI_API_KEY not found in .env file.")
        return None
    try:
        client = genai.Client(api_key=api_key)
        logger.info("Gemini client initialized (model: gemini-2.0-flash-lite)")
        return client
    except Exception as exc:
        logger.error(f"Failed to initialize Gemini client: {exc}")
        return None


_MODEL = "gemini-2.0-flash-lite"
_client: Optional[genai.Client] = _init_client()



def ask_gemini(user_text: str) -> Optional[dict]:
    """
    Send a natural-language command to Gemini and return the parsed JSON dict.

    Args:
        user_text: The transcribed user voice command.

    Returns:
        A dict parsed from Gemini's JSON response, or None if parsing fails.
    """
    if _client is None:
        logger.error("Gemini client not initialized. Cannot process command.")
        return None

    logger.info(f"[Gemini] Prompt: {user_text!r}")

    try:
        response = _client.models.generate_content(
            model=_MODEL,
            contents=user_text,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                temperature=0.1,   # low temperature for deterministic JSON output
            ),
        )
        raw = response.text.strip()
        logger.info(f"[Gemini] Raw response: {raw!r}")
        return _parse_response(raw)
    except Exception as exc:
        logger.error(f"[Gemini] API call failed: {exc}")
        return None


def analyze_image(prompt: str, image: Image) -> str:
    """
    Send an image and a prompt to Gemini and return the textual analysis.
    """
    if _client is None:
        logger.error("Gemini client not initialized. Cannot process image.")
        return "Gemini client is not initialized."

    try:
        response = _client.models.generate_content(
            model=_MODEL,
            contents=[prompt, image],
            config=types.GenerateContentConfig(
                temperature=0.3,
            ),
        )
        return response.text.strip()
    except Exception as exc:
        logger.error(f"[Gemini] Vision API call failed: {exc}")
        return "I had trouble analyzing the image."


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
