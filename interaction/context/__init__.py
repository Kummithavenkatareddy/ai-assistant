"""
Context Engineering & Management Package for Sam / Buddy.
core/context/__init__.py

Provides canonical provider-independent ContextPackage abstractions,
Context Stack components, selective context policies, and ContextManager.
"""

from interaction.context.types import (
    ContextPackage,
    UserInputComponent,
    FactItem,
    ToolDefinition,
    MemoryItem,
    ShortTermContextComponent,
    OutputFormatComponent,
    MemoryProvider,
    RetrievalProvider,
)
from interaction.context.policies import (
    ContextPolicy,
    PolicyConfig,
)
from interaction.context.manager import (
    ContextManager,
    get_context_manager,
    reset_context_manager,
)
from interaction.context.adapter import format_context_for_llm

__all__ = [
    "ContextPackage",
    "UserInputComponent",
    "FactItem",
    "ToolDefinition",
    "MemoryItem",
    "ShortTermContextComponent",
    "OutputFormatComponent",
    "MemoryProvider",
    "RetrievalProvider",
    "ContextPolicy",
    "PolicyConfig",
    "ContextManager",
    "get_context_manager",
    "reset_context_manager",
    "format_context_for_llm",
]

from interaction.context.assembler import ContextAssembler  # noqa: F401
