import contextlib
import contextvars
import json
import os
import threading
from typing import Callable, Iterator, Optional
from PIL.Image import Image

from logs.logger import logger
import providers.llm as ai

_context_builder_lock = threading.Lock()
_gemini_context_builder: Optional[Callable[[str], str]] = None
_SCOPED_GEMINI_CONTEXT_BUILDER: contextvars.ContextVar[Optional[Callable[[str], str]]] = contextvars.ContextVar(
    "sam_scoped_gemini_context_builder",
    default=None,
)


def register_gemini_context_builder(builder: Optional[Callable[[str], str]]) -> None:
    """Registers an optional context builder callback without coupling providers/ to interaction/ or services/."""
    global _gemini_context_builder
    with _context_builder_lock:
        _gemini_context_builder = builder


@contextlib.contextmanager
def gemini_context_builder_scope(builder: Optional[Callable[[str], str]]) -> Iterator[None]:
    """Bind a runtime-scoped Gemini context builder via ContextVar."""
    token = _SCOPED_GEMINI_CONTEXT_BUILDER.set(builder)
    try:
        yield
    finally:
        _SCOPED_GEMINI_CONTEXT_BUILDER.reset(token)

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

10. Click an element on the screen:
    {"action": "click_element", "target": "<text_label_or_description_of_element>", "element_id": "<optional_id>", "x": <optional_x_coordinate>, "y": <optional_y_coordinate>}
    Use when the user requests to click or tap a button, link, video thumbnail, or element on screen.
    Examples:
      {"action": "click_element", "target": "first video thumbnail"}
      {"action": "click_element", "target": "save button"}

11. Input text into an element on the screen:
    {"action": "input_text", "text": "<text_to_type>", "target": "<textbox_label_or_description>", "element_id": "<optional_id>", "x": <optional_x_coordinate>, "y": <optional_y_coordinate>}
    Use when the user requests to type, enter, or input text into a search bar, text box, or field on screen.
    Examples:
      {"action": "input_text", "text": "how to code", "target": "search bar"}

12. Analyze the screen (general structured analysis):
    {"action": "screen_analyze", "question": "<what the user wants to know>"}
    Examples:
      {"action": "screen_analyze", "question": "What is on my screen?"}
      {"action": "screen_analyze", "question": "Read the error message."}

13. Describe the screen (detailed description):
    {"action": "describe_screen", "question": "<what to describe>"}
    Use when the user asks to describe, see, or look at their screen.
    Examples:
      {"action": "describe_screen", "question": "Describe everything visible on my screen."}
      {"action": "describe_screen", "question": "What am I looking at?"}

14. Summarize the screen (concise summary):
    {"action": "screen_summary", "question": "<what to summarize>"}
    Use when the user asks for a summary or explanation of the current page/screen.
    Examples:
      {"action": "screen_summary", "question": "Summarize this page."}
      {"action": "screen_summary", "question": "Explain what I'm viewing."}

15. Screen error analysis (error-focused):
    {"action": "screen_error_analysis", "question": "<what error to analyze>"}
    Use when the user asks about errors, warnings, or what went wrong.
    Examples:
      {"action": "screen_error_analysis", "question": "What error is shown?"}
      {"action": "screen_error_analysis", "question": "Explain this error."}

16. Unknown / unsupported command:
    {"action": "unknown", "reason": "<brief reason>"}

Rules:
- Use "browser_open" when the user says "open YouTube", "go to GitHub", or "open <website>".
- Use "browser_search" when the user says "search <engine> for <query>".
- Use "open_app" only for desktop applications (not websites).
- Normalize app names to lowercase (e.g. "Google Chrome" → "chrome", "Visual Studio Code" → "vscode").
- Normalize site names to lowercase (e.g. "YouTube" → "youtube", "GitHub" → "github").
- Use "click_element" for click or tap instructions targeting screen elements.
- Use "input_text" for typing or entering text into screen inputs or fields.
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


MODELS = ["gemini-3.1-flash-lite", "gemini-2.5-flash", "gemini-2.0-flash-lite", "gemini-2.0-flash"]
_client = None  # Kept as placeholder for compatibility / mocks


def ask_gemini(
    user_text: str,
    *,
    system_instruction: Optional[str] = None,
    context_text: Optional[str] = None,
) -> Optional[dict]:
    """
    Send a natural-language command to Gemini and return the parsed JSON dict.
    Tries the fallback model chain if quota limit or API failures occur.
    """
    extra_ctx = context_text
    if extra_ctx is None:
        scoped_builder = _SCOPED_GEMINI_CONTEXT_BUILDER.get()
        if scoped_builder is not None:
            builder = scoped_builder
        else:
            with _context_builder_lock:
                builder = _gemini_context_builder
        if callable(builder):
            try:
                extra_ctx = builder(user_text) or ""
            except Exception as exc:
                logger.warning(f"[Gemini] Registered context builder error: {exc}")
                extra_ctx = ""

    full_prompt = f"{extra_ctx}Convert the following user input: {user_text}" if extra_ctx else user_text
    logger.info(f"[Gemini] Prompt: {full_prompt!r}")

    try:
        res = ai.generate_chat(
            prompt=full_prompt,
            system_instruction=system_instruction or SYSTEM_PROMPT,
            temperature=0.1,
            provider="gemini"
        )
        raw = res["text"]
        logger.info(f"[Gemini] Raw response: {raw!r}")
        return _parse_response(raw)
    except Exception as exc:
        logger.error(f"[Gemini] AI Gateway call failed: {exc}")
        raise AIUnavailableException("All Gemini models failed or gateway error.") from exc


def analyze_image(prompt: str, image: Image) -> str:
    """
    Send an image and a prompt to Gemini and return the textual analysis.
    Tries the fallback model chain if API failures occur.
    """
    try:
        res = ai.generate_vision(
            prompt=prompt,
            image_data=image,
            temperature=0.3,
            provider="gemini"
        )
        return res["text"]
    except Exception as exc:
        logger.error(f"[Gemini] Vision Gateway call failed: {exc}")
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
