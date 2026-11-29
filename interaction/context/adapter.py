"""
Context Package Adapter for LLM Gateway & Provider Reasoning.
core/context/adapter.py

Converts provider-independent ContextPackage dataclasses into
concrete prompt strings and system instructions for model inference.
"""

from __future__ import annotations

from typing import Tuple, Optional
from interaction.context.types import ContextPackage


def format_context_for_llm(package: ContextPackage) -> Tuple[str, Optional[str]]:
    """
    Serializes a canonical ContextPackage into (prompt, system_instruction)
    suitable for consumption by providers.llm.gateway.generate_chat.
    """
    system_instruction = package.instructions

    sections = []

    # 1. Retrieved Facts (if present)
    if package.retrieved_facts:
        facts_lines = [f"- {f.content}" for f in package.retrieved_facts if f.content]
        if facts_lines:
            sections.append("Relevant Facts:\n" + "\n".join(facts_lines))

    # 2. Long-term memory / preferences (if present)
    if package.long_term_memory:
        mem_lines = [f"- {m.key}: {m.value}" for m in package.long_term_memory if m.value]
        if mem_lines:
            sections.append("User Preferences & Memory:\n" + "\n".join(mem_lines))

    # 3. Short-term context (recent conversation turns)
    if package.short_term_context and package.short_term_context.recent_turns:
        history_lines = []
        for msg in package.short_term_context.recent_turns:
            role = msg.get("role", "user").capitalize()
            content = msg.get("content") or msg.get("text") or ""
            if content:
                history_lines.append(f"{role}: {content}")
        if history_lines:
            sections.append("Recent Conversation:\n" + "\n".join(history_lines))

    # 4. Current User Input
    user_text = ""
    if package.user_input:
        user_text = package.user_input.normalized_text or package.user_input.original_text

    if sections:
        prompt = "\n\n".join(sections) + f"\n\nUser: {user_text}\nAssistant:"
    else:
        prompt = user_text

    return prompt, system_instruction
