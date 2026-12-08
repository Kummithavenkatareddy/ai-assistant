"""
Context Selection Policies for Sam / Buddy.
core/context/policies.py

Determines which Context Stack layers and budget limits should be
active for a given interaction type and runtime situation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from typing import Optional, Dict, Any, List

from contracts.decision_routing import InteractionType


def _load_budget_overrides() -> Dict[str, Any]:
    """Reads optional context_budgets overrides cleanly from config/settings."""
    try:
        from config.settings import get_setting  # noqa: PLC0415
        cfg = get_setting("context_budgets", {})
        if isinstance(cfg, dict):
            return cfg
    except Exception:
        pass
    return {}


@dataclass
class PolicyConfig:
    """Configured component inclusions and size bounds for context assembly."""
    include_instructions: bool = True
    include_user_input: bool = True
    include_short_term_context: bool = True
    include_tools: bool = False
    include_retrieved_facts: bool = False
    include_long_term_memory: bool = False
    include_output_format: bool = True

    # Item-count budgets
    max_recent_turns: int = 5
    max_retrieved_facts: int = 5
    max_memory_items: int = 5
    max_tools: int = 10

    # Role-specific character budgets (deterministic trimming; zero per-turn LLM summarization)
    max_total_chars: int = 6000
    max_facts_chars: int = 1800
    max_memory_chars: int = 1200
    max_history_chars: int = 2000
    allow_llm_summarization: bool = False

    # Capability filtering
    allowed_tool_categories: List[str] = field(default_factory=list)


class ContextPolicy:
    """
    Authoritative policy resolver.
    Translates InteractionType and session state into concrete assembly instructions.
    """

    def resolve_config(
        self,
        interaction_type: InteractionType,
        active_task_id: Optional[str] = None,
        pending_interaction: Optional[Dict[str, Any]] = None,
    ) -> PolicyConfig:
        """Determines required context components based on interaction type."""
        overrides = _load_budget_overrides()
        role_ov = overrides.get(interaction_type.value, {}) if isinstance(overrides, dict) else {}

        if interaction_type == InteractionType.CHAT:
            cfg = PolicyConfig(
                include_instructions=True,
                include_user_input=True,
                include_short_term_context=True,
                include_tools=False,  # CHAT does not expose execution tools
                include_retrieved_facts=False,
                include_long_term_memory=True,
                include_output_format=True,
                max_recent_turns=5,
                max_memory_items=3,
                max_tools=0,
                max_total_chars=3600,
                max_facts_chars=0,
                max_memory_chars=900,
                max_history_chars=1600,
                allow_llm_summarization=False,
            )

        elif interaction_type == InteractionType.TASK:
            cfg = PolicyConfig(
                include_instructions=True,
                include_user_input=True,
                include_short_term_context=True,
                include_tools=True,  # TASK includes action capabilities
                include_retrieved_facts=True,
                include_long_term_memory=True,
                include_output_format=True,
                max_recent_turns=5,
                max_tools=10,
                max_retrieved_facts=5,
                max_memory_items=3,
                max_total_chars=7200,
                max_facts_chars=2200,
                max_memory_chars=1200,
                max_history_chars=1800,
                allow_llm_summarization=False,
                allowed_tool_categories=["task", "app", "browser", "whatsapp", "system"],
            )

        elif interaction_type == InteractionType.CLARIFICATION:
            cfg = PolicyConfig(
                include_instructions=True,
                include_user_input=True,
                include_short_term_context=True,
                include_tools=False,
                include_retrieved_facts=False,
                include_long_term_memory=False,
                include_output_format=True,
                max_recent_turns=3,
                max_tools=0,
                max_total_chars=2400,
                max_facts_chars=0,
                max_memory_chars=0,
                max_history_chars=1200,
                allow_llm_summarization=False,
            )

        elif interaction_type in (InteractionType.TASK_CONTROL, InteractionType.IGNORE):
            # Deterministic control or ignored noise skips expensive context assembly
            cfg = PolicyConfig(
                include_instructions=False,
                include_user_input=True,
                include_short_term_context=False,
                include_tools=False,
                include_retrieved_facts=False,
                include_long_term_memory=False,
                include_output_format=False,
                max_recent_turns=0,
                max_tools=0,
                max_retrieved_facts=0,
                max_memory_items=0,
                max_total_chars=1000,
                max_facts_chars=0,
                max_memory_chars=0,
                max_history_chars=0,
                allow_llm_summarization=False,
            )

        else:
            cfg = PolicyConfig()

        if isinstance(role_ov, dict):
            for field_name in (
                "max_recent_turns",
                "max_retrieved_facts",
                "max_memory_items",
                "max_tools",
                "max_total_chars",
                "max_facts_chars",
                "max_memory_chars",
                "max_history_chars",
            ):
                if field_name in role_ov and isinstance(role_ov[field_name], int) and role_ov[field_name] >= 0:
                    setattr(cfg, field_name, role_ov[field_name])
        return cfg
