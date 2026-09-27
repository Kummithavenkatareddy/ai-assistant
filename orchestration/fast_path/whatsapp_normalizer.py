"""
Fast Local Semantic Normalizer for WhatsApp voice utterances.
Invokes Fast Local LLM via AI Gateway exclusively as a fallback
when deterministic normalization cannot confidently parse or separate the command.
"""

from __future__ import annotations

import json
import re
from typing import Optional, Dict, Any
from logs.logger import logger

SYSTEM_PROMPT = (
    "You are a strict WhatsApp command parser. Extract the intended contact and message.\n"
    "Output MUST be valid STRICT JSON matching this schema:\n"
    "{\n"
    '  "contact": "name of contact",\n'
    '  "message": "exact message to send",\n'
    '  "confidence": float between 0.0 and 1.0\n'
    "}\n"
    "Rules:\n"
    "- Do not invent a contact or message.\n"
    "- Do not paraphrase unnecessarily; preserve user wording and meaning.\n"
    "- Do not include filler words like 'saying', 'that', 'message:' in the message.\n"
    "- Output ONLY the JSON object, nothing else."
)


def normalize_whatsapp_utterance_semantic(text: str) -> Optional[Dict[str, Any]]:
    """
    Invokes Fast Local Qwen3 model via AI Gateway to parse complex or noisy voice transcripts.
    """
    if not text or not isinstance(text, str):
        return None

    try:
        from providers.llm.gateway import generate_chat, RoutingPolicy
        logger.info(f"[SemanticNormalizer] Requesting fast local semantic parsing for: '{text}'")
        res = generate_chat(
            prompt=f"Parse this WhatsApp voice command: \"{text}\"",
            system_instruction=SYSTEM_PROMPT,
            policy=RoutingPolicy.FAST_LOCAL,
            temperature=0.0
        )
        response_text = res.get("text", "").strip()

        # Extract JSON block
        json_match = re.search(r'\{.*\}', response_text, re.DOTALL)
        if json_match:
            data = json.loads(json_match.group(0))
            contact = (data.get("contact") or data.get("recipient") or "").strip()
            message = data.get("message", "").strip()
            confidence = float(data.get("confidence", 0.0))

            if contact and message:
                from orchestration.fast_path.whatsapp_parser import normalize_message_text
                clean_msg = normalize_message_text(message)
                logger.info(
                    f"[WHATSAPP_PARSE]\n"
                    f"recipient='{contact}'\n"
                    f"message='{clean_msg}'"
                )
                return {
                    "action": "whatsapp_send",
                    "contact": contact,
                    "message": clean_msg,
                    "recipient_type": "NAME",
                    "confidence": confidence,
                    "source": "semantic_fast_local"
                }
    except Exception as exc:
        logger.warning(f"[SemanticNormalizer] Fast local semantic normalization skipped/failed: {exc}")

    return None
