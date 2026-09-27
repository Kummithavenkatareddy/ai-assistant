"""
Cross-App Data Bindings for Sam V2.
Migrated to workflows/cross_app/bindings.py during Phase E8.

Provides typed, validated data-flow bindings between cross-application workflow steps.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Any, Optional, List, Tuple

from workflows.base.compiler import DataBinding
from core.slot_types import SlotValidator, SlotType


@dataclass
class CrossAppDataBinding(DataBinding):
    """
    Explicit, strongly-typed data flow binding across applications.
    Example:
        source_step_id = "step_1" (browser.search)
        output_field = "result_text"
        target_input_name = "message" (whatsapp.send)
        expected_type = "string"
    """
    expected_type: Optional[str] = None
    transformer: Optional[str] = None  # e.g., "first_element", "to_string"

    def to_dict(self) -> Dict[str, Any]:
        d = super().to_dict()
        if self.expected_type:
            d["expected_type"] = self.expected_type
        if self.transformer:
            d["transformer"] = self.transformer
        return d

    def extract_and_validate(self, source_output: Dict[str, Any]) -> Tuple[bool, Any, Optional[str]]:
        """
        Extracts the output field from the source step result, applies optional transformer,
        and validates against expected type.
        """
        if self.output_field not in source_output:
            return False, None, f"Source output does not contain field '{self.output_field}'."

        val = source_output[self.output_field]

        # Apply basic transformers if defined
        if self.transformer == "first_element" and isinstance(val, (list, tuple)):
            val = val[0] if val else ""
        elif self.transformer == "to_string":
            val = str(val)

        # Type validation if specified
        if self.expected_type:
            target_type_str = self.expected_type.upper()
            if target_type_str in ("STR", "STRING", "TEXT"):
                if not isinstance(val, str):
                    val = str(val)
            elif target_type_str in ("INT", "INTEGER", "NUMBER"):
                try:
                    val = int(val)
                except (ValueError, TypeError):
                    return False, None, f"Expected integer for '{self.target_input_name}', got {type(val).__name__}"

        return True, val, None


class BindingValidator:
    """Validates cross-app data bindings during workflow compilation."""

    @staticmethod
    def validate_bindings(
        bindings: List[DataBinding],
        step_output_schemas: Dict[str, List[str]],
    ) -> Tuple[bool, Optional[str]]:
        """
        Validates that all bindings reference existing steps and produced output fields.
        """
        for b in bindings:
            if b.source_step_id not in step_output_schemas:
                return False, f"Binding references unknown source step '{b.source_step_id}'."
            produced_fields = step_output_schemas[b.source_step_id]
            if b.output_field not in produced_fields:
                return False, (
                    f"Binding field '{b.output_field}' is not produced by step '{b.source_step_id}'. "
                    f"Available fields: {produced_fields}"
                )
        return True, None


__all__ = [
    "CrossAppDataBinding",
    "BindingValidator",
]
