import json
from typing import Any
from logs.logger import logger
from brain.rule_engine import RuleEngine
from brain.gemini_client import ask_gemini, AIUnavailableException
from core.intent_result import IntentResult
from core.llm_providers.ollama_client import OllamaClient

_rule_engine = RuleEngine()
_ollama_client = OllamaClient()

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

def _clean_json_text(text: str) -> str:
    """Strips markdown code blocks from LLM responses."""
    text = text.strip()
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

def _ollama_llm(text: str, fallback_count: int = 0) -> Any:
    """
    Sends the user input to Ollama and parses the response.
    Implements a single-retry Failure Guard on invalid JSON.
    """
    prompt = """You are an AI command parser for a desktop assistant.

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
- screen_analyze: {"action": "screen_analyze", "question": "<question>"}
- unknown: {"action": "unknown", "reason": "<reason>"}

User input:
{text}

Return format:
[ { "action": "...", "target/query": "..." } ]
""".replace("{text}", text)

    try:
        raw_response = _ollama_client.ask(prompt)
        cleaned_response = _clean_json_text(raw_response)
        parsed_data = json.loads(cleaned_response)
        return _normalize_llm_json(parsed_data, source="ollama", fallback_count=fallback_count)
    except (json.JSONDecodeError, ValueError) as exc:
        logger.warning(f"[llm_router] Initial Ollama response was not valid JSON: {exc}. Retrying once...")
        
        retry_prompt = """You are an AI command parser for a desktop assistant.

Convert user input into STRICT JSON only.
No explanation. No markdown. No extra text.

Your previous response was NOT valid JSON. You must return ONLY a valid JSON list.
Return format:
[ { "action": "...", "target/query": "..." } ]

Original user input:
{text}
""".replace("{text}", text)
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

def route_intent(text: str) -> Any:
    """
    Unified AI intent router.
    Rule Engine → Ollama (Llama 3) → Gemini Fallback → Safe Response
    """
    if not text or not text.strip():
        return IntentResult(action="unknown", parameters={"reason": "Empty input"}, matched_by="fallback")

    # 1. Rule Engine (fast deterministic commands)
    rule_result = _rule_engine.match(text)
    if rule_result is not None:
        logger.info(f"[llm_router] Resolved via Rule Engine (direct bypass) → action={rule_result.action}")
        rule_result.matched_by = "rule_engine"
        rule_result.fallback_count = 0
        return rule_result

    # 2. Try Ollama local Llama 3
    try:
        logger.info(f"[llm_router] Querying Ollama local Llama 3 for: '{text}'")
        return _ollama_llm(text, fallback_count=0)
    except Exception as exc:
        # Fallback to Gemini on Ollama JSON or connection/timeout exceptions
        logger.warning(f"[llm_router] Ollama execution failed/JSON invalid ({exc}). Cascading to Gemini...")
        try:
            return _gemini_fallback(text, fallback_count=1)
        except AIUnavailableException as ai_exc:
            logger.error(f"[llm_router] Gemini AI service unavailable: {ai_exc}")
            return IntentResult(
                action="ai_unavailable",
                parameters={"reason": str(ai_exc)},
                source="gemini",
                matched_by="gemini",
                fallback_count=1
            )
        except Exception as gem_exc:
            logger.error(f"[llm_router] Gemini fallback failed: {gem_exc}. Returning safe response.")
            return SAFE_FALLBACK_RESPONSE
