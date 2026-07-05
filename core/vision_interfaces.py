"""
Vision readiness interface extensions.
Provides registration hooks for upcoming Neural Vision capabilities.
"""

from abc import ABC, abstractmethod
from typing import Dict, Any, List, Optional, Callable

class ContextPlugin(ABC):
    """Interface for desktop context plugins (e.g. OCR, layout parsing)."""
    @abstractmethod
    def on_poll(self, context: Dict[str, Any]) -> None:
        """Called during each poll cycle of DesktopContextManager to augment context."""
        pass

class ContextInjector(ABC):
    """Interface for conversation manager context injectors (e.g. screen summary prompts)."""
    @abstractmethod
    def inject_context(self, user_input: str, current_context: str) -> str:
        """Called by ConversationManager to inject custom LLM context prompts."""
        pass

class GoalPlannerPlugin(ABC):
    """Interface for executive agent goal planning plugins (e.g. click coordinates, visual flow)."""
    @abstractmethod
    def on_plan_goal(self, goal_text: str, plan_data: Dict[str, Any]) -> None:
        """Called after the high-level goal planning phase to inspect or augment the planned tasks."""
        pass

    @abstractmethod
    def on_replan(self, failed_task: str, execution_summary: Dict[str, Any], plan_data: Dict[str, Any]) -> None:
        """Called during replanning on failure to adapt plans visually or dynamically."""
        pass
