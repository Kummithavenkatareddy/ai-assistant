"""
Ambiguity Resolver module.
Handles visual ambiguity by constructing VisualQuestion objects with options described by their sector/parent.
"""

from dataclasses import dataclass
from typing import List, Optional
from services.vision.ui_grounding import GroundedElement


@dataclass
class VisualQuestion:
    """Contains information about an ambiguous visual choice to prompt the user."""
    question: str
    options: List[GroundedElement]
    context_query: str


class AmbiguityResolver:
    """Resolves target reference conflicts when multiple elements match a single description."""

    @staticmethod
    def resolve(matches: List[GroundedElement], query: str) -> Optional[VisualQuestion]:
        """
        Analyzes matches. If len(matches) > 1, returns a VisualQuestion structure.
        Otherwise returns None.
        """
        if len(matches) <= 1:
            return None
            
        options_descriptions = []
        for idx, elem in enumerate(matches):
            pos = elem.relative_position.replace("_", " ").lower()
            desc = f"{idx + 1}. {elem.type} labeled '{elem.label}' on the {pos}"
            if elem.parent:
                desc += f" (inside container '{elem.parent}')"
            options_descriptions.append(desc)
            
        choices_str = "\n".join(options_descriptions)
        prompt_question = (
            f"I found {len(matches)} elements matching '{query}'.\n"
            f"Could you clarify which one you mean?\n"
            f"{choices_str}"
        )
        
        return VisualQuestion(
            question=prompt_question,
            options=matches,
            context_query=query
        )
