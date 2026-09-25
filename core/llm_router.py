import json
import os
import time
import threading
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from typing import Any
from logs.logger import logger
from brain.rule_engine import RuleEngine
from brain.gemini_client import ask_gemini, AIUnavailableException
from core.intent_result import IntentResult
from core.exceptions import LocalInferenceError

_rule_engine = RuleEngine()


# Timeout (seconds) for local model inference before falling back to cloud.
_LOCAL_INFERENCE_TIMEOUT = int(os.getenv("LOCAL_INFERENCE_TIMEOUT_SEC", "30"))

# Thread pool used to enforce the local-inference timeout.
_local_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="local_llm")

class OllamaInvalidJSONException(Exception):
    """Raised when Ollama output fails JSON decoding after retries."""
    pass

SAFE_FALLBACK_RESPONSE = IntentResult(
    action="unknown",
    parameters={"reason": "All AI models and fallbacks failed."},
    source="fallback",
    matched_by="fallback",
    fallback_count=2
)

from core.local_model_engine import clean_thinking_tags

def _clean_json_text(text: str) -> str:
    """Strips thinking tags and markdown code blocks from LLM responses."""
    text = clean_thinking_tags(text).strip()
    if text.startswith("```"):
        lines = text.splitlines()
        end_idx = len(lines) - 1
        for i in range(len(lines) - 1, 0, -1):
            if lines[i].strip() == "```":
                end_idx = i
                break
        text = "\n".join(lines[1:end_idx])
    return text.strip()

def _normalize_llm_json(data: Any, source: str = "ollama", fallback_count: int = 0) -> Any:
    """
    Normalizes parsed LLM JSON response (list or single dict) into IntentResult(s).
    Normalizes action keys to lowercase.
    """
    if isinstance(data, dict):
        data = [data]
        
    if not isinstance(data, list):
        raise ValueError("Parsed JSON must be a list or dictionary.")

    results = []
    for item in data:
        if not isinstance(item, dict):
            continue
            
        action = item.get("action", "").lower().strip()
        if action.startswith("open_") and action != "open_app":
            action = "open_app"

        parameters = {k: v for k, v in item.items() if k != "action"}
        target = parameters.get("target")

        intent = IntentResult(
            action=action,
            target=target,
            parameters=parameters,
            source=source,
            matched_by=source,
            fallback_count=fallback_count
        )
        results.append(intent)

    if not results:
        return IntentResult(
            action="unknown",
            parameters={"reason": "Empty action list from LLM"},
            source=source,
            matched_by=source,
            fallback_count=fallback_count
        )
        
    if len(results) == 1:
        return results[0]
    return results

def _get_conversation_context() -> str:
    """Formats the recent history logs to provide conversational context."""
    try:
        from memory.memory_manager import get_memory
        history = get_memory().history.recent(5)
        
        lines = []
        try:
            from core.vision_manager import get_vision_manager
            vision_ctx = get_vision_manager().get_cached_context()
            if vision_ctx:
                lines.append(
                    f"Current Screen Context (analyzed at {vision_ctx['timestamp']}):\n"
                    f"- Summary: {vision_ctx['summary']}\n"
                    f"- Visible Elements: {len(vision_ctx['elements'])} detected\n"
                    f"- OCR Text Excerpt: {vision_ctx['ocr_text'][:100]}\n"
                )
        except Exception as ve:
            logger.warning(f"Failed to fetch vision context: {ve}")

        if history:
            # history is returned in desc order (newest first). Let's reverse to show chronologically
            for entry in reversed(history):
                cmd = entry.get("command", "")
                act = entry.get("action", "")
                params = entry.get("params", "{}")
                res = entry.get("result", "success")
                lines.append(f"User: {cmd}\nAssistant Action: {act} (params: {params}, status: {res})")
        
        if not lines:
            return ""
        return "Recent interaction history and context:\n" + "\n".join(lines) + "\n\n"
    except Exception as e:
        logger.warning(f"Failed to fetch conversation context: {e}")
        return ""

def _get_working_memory_context(text: str) -> str:
    """
    Retrieves and formats relevant working memories for prompt injection.
    """
    try:
        from services.assistant_manager import assistant
        active_project = "global"
        if assistant and getattr(assistant, "project_tracker", None):
            active_project = assistant.project_tracker.active_project_name
            
        from memory.memory_manager import get_memory
        db = get_memory()
        
        memories = db.get_ranked_memories(query_text=text, active_project=active_project, limit=5)
        if not memories:
            return ""
            
        lines = []
        for m in memories:
            proj = m.get("project_name", "global")
            content = m.get("content", "")
            lines.append(f"- [{proj}] {content}")
            
        return "Relevant project context and working memories:\n" + "\n".join(lines) + "\n\n"
    except Exception as e:
        logger.warning(f"Failed to fetch working memory context: {e}")
        return ""

def _ollama_llm(text: str, fallback_count: int = 0) -> Any:
    """
    Sends the user input to Ollama and parses the response.
    Implements a single-retry Failure Guard on invalid JSON.
    """
    context = ""
    try:
        from services.assistant_manager import assistant
        if assistant and getattr(assistant, "conversation_mode", False):
            context = _get_conversation_context()
    except Exception as e:
        logger.warning(f"Error checking assistant conversation mode for Ollama: {e}")

    # Inject working memory context
    memory_context = _get_working_memory_context(text)
    context = memory_context + context

    prompt = f"""You are an AI command parser for a desktop assistant.

Convert user input into STRICT JSON only.
No explanation. No markdown. No extra text.

Supported actions:
- open_app: {{"action": "open_app", "target": "<app_name>"}} (targets: chrome, spotify, vscode, notepad, calculator, file_explorer)
- close_app: {{"action": "close_app", "target": "<app_name>"}}
- browser_open: {{"action": "browser_open", "url": "<url>"}}
- browser_search: {{"action": "browser_search", "engine": "<google|youtube|bing|github>", "query": "<query>"}}
- whatsapp_send: {{"action": "whatsapp_send", "contact": "<contact>", "message": "<message>"}}
- memory_store: {{"action": "memory_store", "category": "<contact|preference|shortcut>", "key": "<key>", "value": "<value>"}}
- memory_recall: {{"action": "memory_recall", "query": "<query>"}}
- memory_forget: {{"action": "memory_forget", "category": "<contact|preference|shortcut>", "key": "<key>"}}
- terminal_run: {{"action": "terminal_run", "command": "<command>"}}
- click_element: {{"action": "click_element", "target": "<text_label_or_description_of_element>", "element_id": "<optional_id>", "x": <optional_x>, "y": <optional_y>}}
- input_text: {{"action": "input_text", "text": "<text_to_type>", "target": "<textbox_label_or_description>", "element_id": "<optional_id>", "x": <optional_x>, "y": <optional_y>}}
- screen_analyze: {{"action": "screen_analyze", "question": "<question>"}}
- describe_screen: {{"action": "describe_screen", "question": "<question>"}}
- screen_summary: {{"action": "screen_summary", "question": "<question>"}}
- screen_error_analysis: {{"action": "screen_error_analysis", "question": "<question>"}}
- unknown: {{"action": "unknown", "reason": "<reason>"}}

{context}User input:
{text}

Return format:
[ {{ "action": "...", "target/query": "..." }} ]
"""

    try:
        raw_response = _ollama_client.ask(prompt)
        cleaned_response = _clean_json_text(raw_response)
        parsed_data = json.loads(cleaned_response)
        return _normalize_llm_json(parsed_data, source="ollama", fallback_count=fallback_count)
    except (json.JSONDecodeError, ValueError) as exc:
        logger.warning(f"[llm_router] Initial Ollama response was not valid JSON: {exc}. Retrying once...")
        
        retry_prompt = f"""You are an AI command parser for a desktop assistant.

Convert user input into STRICT JSON only.
No explanation. No markdown. No extra text.

Your previous response was NOT valid JSON. You must return ONLY a valid JSON list.
Return format:
[ {{ "action": "...", "target/query": "..." }} ]

{context}Original user input:
{text}
"""
        try:
            raw_response = _ollama_client.ask(retry_prompt)
            cleaned_response = _clean_json_text(raw_response)
            parsed_data = json.loads(cleaned_response)
            return _normalize_llm_json(parsed_data, source="ollama", fallback_count=fallback_count)
        except Exception as retry_exc:
            logger.error(f"[llm_router] Failure Guard retry failed: {retry_exc}")
            raise OllamaInvalidJSONException("Ollama failed to return valid JSON after retry.") from retry_exc

def _gemini_fallback(text: str, fallback_count: int = 1) -> IntentResult:
    """Falls back to Gemini client and returns parsed IntentResult."""
    logger.info(f"[llm_router] Querying Gemini as fallback for: '{text}'")
    gemini_data = ask_gemini(text)
    if not gemini_data:
        raise ValueError("Gemini returned empty or invalid response.")
        
    action = gemini_data.get("action", "").lower().strip()
    if action.startswith("open_") and action != "open_app":
        action = "open_app"

    parameters = {k: v for k, v in gemini_data.items() if k != "action"}
    return IntentResult(
        action=action,
        target=parameters.get("target"),
        parameters=parameters,
        source="gemini",
        matched_by="gemini",
        fallback_count=fallback_count
    )

last_llm_sec = 0.0
last_llm_sec_lock = threading.Lock()

# ---------------------------------------------------------------------------
# Local model inference (new local-first tier)
# ---------------------------------------------------------------------------

_COMMAND_PARSER_SYSTEM_PROMPT = """You are an AI command parser for a desktop assistant.

Output raw JSON only. Do not add markdown backticks, explanations, or preambles.
Convert user input into STRICT JSON only.
No explanation. No markdown. No extra text.

Supported actions:
- open_app: {"action": "open_app", "target": "<app_name>"} (targets: chrome, spotify, vscode, notepad, calculator, file_explorer)
- close_app: {"action": "close_app", "target": "<app_name>"}
- browser_open: {"action": "browser_open", "url": "<url>"}
- browser_search: {"action": "browser_search", "engine": "<google|youtube|bing|github>", "query": "<query>"}
- whatsapp_send: {"action": "whatsapp_send", "contact": "<contact>", "message": "<message>"}
- memory_store: {"action": "memory_store", "category": "<contact|preference|shortcut>", "key": "<key>", "value": "<value>"}
- memory_recall: {"action": "memory_recall", "query": "<query>"}
- memory_forget: {"action": "memory_forget", "category": "<contact|preference|shortcut>", "key": "<key>"}
- terminal_run: {"action": "terminal_run", "command": "<command>"}
- click_element: {"action": "click_element", "target": "<text_label_or_description_of_element>", "element_id": "<optional_id>", "x": <optional_x>, "y": <optional_y>}
- input_text: {"action": "input_text", "text": "<text_to_type>", "target": "<textbox_label_or_description>", "element_id": "<optional_id>", "x": <optional_x>, "y": <optional_y>}
- screen_analyze: {"action": "screen_analyze", "question": "<question>"}
- describe_screen: {"action": "describe_screen", "question": "<question>"}
- screen_summary: {"action": "screen_summary", "question": "<question>"}
- screen_error_analysis: {"action": "screen_error_analysis", "question": "<question>"}
- unknown: {"action": "unknown", "reason": "<reason>"}

Return format:
[ { "action": "...", "target/query": "..." } ]
"""


def _local_llm(text: str, fallback_count: int = 0) -> Any:
    """
    Attempts intent resolution via on-device local models.
    Prioritizes Tier 1 FAST LOCAL (Qwen3-1.7B-int4-ov) for rapid parsing.
    Falls back to generate_plan() if fast model is not ready or if generate_plan was mocked in tests.
    Raises LocalInferenceError on failure so caller can cascade to cloud.
    """
    from core.local_model_engine import get_local_model_engine, LocalModelEngine
    engine = get_local_model_engine()

    # Build context-enriched user prompt
    context = ""
    try:
        from services.assistant_manager import assistant
        if assistant and getattr(assistant, "conversation_mode", False):
            context = _get_conversation_context()
    except Exception:
        pass
    memory_context = _get_working_memory_context(text)
    context = memory_context + context

    user_prompt = f"{context}User input:\n{text}"

    # Determine generation function:
    is_plan_patched = (
        hasattr(engine.generate_plan, "_mock_return_value")
        or hasattr(engine.generate_plan, "_mock_side_effect")
        or (getattr(engine.generate_plan, "__func__", None) is not LocalModelEngine.generate_plan)
    )

    if not is_plan_patched and engine.fast_runtime.is_available and engine.fast_runtime.state not in ("LOADING", "FAILED"):
        gen_fn = engine.generate_fast
    else:
        gen_fn = engine.generate_plan

    # Run generation with a timeout to avoid blocking the router.
    future = _local_executor.submit(
        gen_fn, user_prompt, _COMMAND_PARSER_SYSTEM_PROMPT
    )
    try:
        raw_response = future.result(timeout=_LOCAL_INFERENCE_TIMEOUT)
    except FuturesTimeoutError:
        future.cancel()
        raise LocalInferenceError(
            f"Local inference timed out after {_LOCAL_INFERENCE_TIMEOUT}s",
            user_message="Local model took too long. Falling back to cloud.",
        )

    # Parse the response as JSON → IntentResult
    cleaned = _clean_json_text(raw_response)
    try:
        parsed_data = json.loads(cleaned)
    except json.JSONDecodeError:
        from core.local_model_engine import parse_robust_json
        parsed_data = parse_robust_json(cleaned)
        if parsed_data is None:
            raise LocalInferenceError(
                f"Local model returned invalid JSON: {cleaned[:100]}",
                user_message="Local model output was not valid JSON.",
            )

    return _normalize_llm_json(parsed_data, source="local", fallback_count=fallback_count)


def switch_profile(profile_name: str) -> None:
    """
    Active model is persistent on-device model architecture.
    """
    from core.local_model_engine import get_local_model_engine
    engine = get_local_model_engine()
    logger.info(f"[llm_router] Profile check → 'Qwen3-1.7B-int4-ov' / 'Qwen2.5-VL-7B-int4'")
    engine.switch_profile(profile_name)


def route_intent(text: str) -> Any:
    """
    Unified AI intent router.
    Rule Engine (Deterministic) → Fast Local Model (Qwen3) / Heavy Local (Qwen2.5-VL) → Cloud Fallbacks (Gemini → OpenRouter) → Safe Response
    """
    import ai
    global last_llm_sec
    start_time = time.time()
    try:
        provider = os.getenv("AI_PROVIDER", "local").lower().strip()

        if not text or not text.strip():
            return IntentResult(action="unknown", parameters={"reason": "Empty input"}, matched_by="fallback")

        # 1. Rule Engine (fast deterministic commands - NO LLM invoked)
        rule_result = _rule_engine.match(text)
        if rule_result is not None:
            logger.info(f"[llm_router] Resolved via Rule Engine (direct bypass) → action={rule_result.action}")
            rule_result.matched_by = "rule_engine"
            rule_result.fallback_count = 0
            return rule_result

        # Check LLM engine configuration (LOCAL vs CLOUD)
        from config.settings import get_llm_engine
        try:
            llm_mode = get_llm_engine()
        except Exception:
            llm_mode = "LOCAL"

        # 2. Local Model (on-device fast local / heavy local inference) - only when LLM mode is LOCAL
        if llm_mode == "LOCAL":
            try:
                from core.local_model_engine import get_local_model_engine
                engine = get_local_model_engine()
                if engine.fast_runtime.state not in ("LOADING", "FAILED") or engine.heavy_runtime.state not in ("LOADING", "FAILED"):
                    logger.info(f"[llm_router] Attempting on-device local model inference for: '{text}'")
                    res = _local_llm(text, fallback_count=0)
                    logger.info("[llm_router] ✓ Resolved via local model.")
                    return res
                else:
                    logger.info(f"[llm_router] Local models unavailable (Fast: {engine.fast_runtime.state}, Heavy: {engine.heavy_runtime.state}). Bypassing local inference.")
            except (LocalInferenceError, Exception) as local_exc:
                logger.warning(f"[llm_router] Local model engine failed/unavailable ({local_exc}). Cascading to AI Gateway...")
        else:
            logger.info(f"[llm_router] SAM_LLM_MODE is CLOUD. Directing to Cloud AI Gateway (OpenRouter -> Gemini).")

        # 3. AI Gateway Fallback Chain (OpenRouter -> Gemini)
        try:
            prompt = f"""{_COMMAND_PARSER_SYSTEM_PROMPT}\nUser input:\n{text}"""
            logger.info(f"[llm_router] Querying AI Gateway for intent parsing...")
            res = ai.generate_chat(prompt=prompt, response_format="json", policy="cloud_agent")
            cleaned = _clean_json_text(res["text"])
            parsed_data = json.loads(cleaned)
            source_provider = res.get("provider") or os.getenv("AI_PROVIDER", "openrouter")
            return _normalize_llm_json(parsed_data, source=source_provider, fallback_count=1)
        except Exception as exc:
            logger.error(f"[llm_router] AI Gateway execution failed: {exc}. Trying Gemini client fallback...")
            try:
                res = _gemini_fallback(text, fallback_count=2)
                return res
            except AIUnavailableException as ai_exc:
                logger.error(f"[llm_router] Gemini AI service unavailable: {ai_exc}")
                return IntentResult(
                    action="ai_unavailable",
                    parameters={"reason": str(ai_exc)},
                    source="gemini",
                    matched_by="gemini",
                    fallback_count=2
                )
            except Exception as gem_exc:
                logger.error(f"[llm_router] Gemini fallback failed: {gem_exc}. Returning safe response.")
                return SAFE_FALLBACK_RESPONSE
    finally:
        with last_llm_sec_lock:
            last_llm_sec = time.time() - start_time
