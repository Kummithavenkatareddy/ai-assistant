"""
Context Selection Policies for Sam / Buddy.
core/context/policies.py

Determines which Context Stack layers and budget limits should be
active for a given interaction type and runtime situation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List

from contracts.decision_routing import InteractionType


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

    # Budgets
    max_recent_turns: int = 5
    max_retrieved_facts: int = 5
    max_memory_items: int = 5
    max_tools: int = 10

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
        if interaction_type == InteractionType.CHAT:
            return PolicyConfig(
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
            )

        elif interaction_type == InteractionType.TASK:
            return PolicyConfig(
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
                allowed_tool_categories=["task", "app", "browser", "whatsapp", "system"],
            )

        elif interaction_type == InteractionType.CLARIFICATION:
            return PolicyConfig(
                include_instructions=True,
                include_user_input=True,
                include_short_term_context=True,
                include_tools=False,
                include_retrieved_facts=False,
                include_long_term_memory=False,
                include_output_format=True,
                max_recent_turns=3,
                max_tools=0,
            )

        elif interaction_type in (InteractionType.TASK_CONTROL, InteractionType.IGNORE):
            # Deterministic control or ignored noise skips expensive context assembly
            return PolicyConfig(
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
            )

        return PolicyConfig()
