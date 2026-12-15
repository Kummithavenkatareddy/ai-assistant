"""
Semantic Element Resolver and Target Grounding for Browser Automation.
capabilities/browser/semantic_resolver.py

Grounds natural language intent, aliases, and semantic descriptors
(e.g., 'source field', 'leaving from', 'destination field', 'date')
to concrete, verified element_ids from the CURRENT BrowserObservation.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple, Any, Union
from dataclasses import dataclass

from logs.logger import logger
from contracts.browser import (
    BrowserObservation,
    SemanticElement,
    BrowserElementRef,
    SemanticDOM,
)


@dataclass
class ResolutionResult:
    """Structured result of semantic element resolution."""
    success: bool
    element: Optional[SemanticElement] = None
    element_id: Optional[str] = None
    confidence: float = 0.0
    matched_by: str = ""  # exact_id, accessible_name, label, placeholder, alias, semantic_role
    error: Optional[str] = None


class SemanticResolver:
    """
    Authoritative resolver that maps abstract/semantic target descriptors
    to grounded, observed element_ids in the live BrowserObservation.

    Prevents raw strings like 'source field' or 'destination field'
    from reaching the execution layer.
    """

    SEMANTIC_ALIASES: Dict[str, List[str]] = {
        "source": [
            "source", "source field", "from", "origin", "departure",
            "leaving from", "leaving", "boarding", "start city", "from station", "src"
        ],
        "destination": [
            "destination", "destination field", "to", "arrival", "going to",
            "going", "drop", "arrival city", "to station", "dest"
        ],
        "date": [
            "date", "date field", "travel date", "journey date", "departure date",
            "depart", "when", "journey", "travel day", "calendar"
        ],
        "search": [
            "search", "find", "search buses", "find buses", "search flights",
            "search trains", "submit", "book now", "search button"
        ],
        "passenger_name": ["name", "full name", "passenger", "traveller", "first name"],
        "phone": ["mobile", "phone", "contact", "mobile number", "phone number"],
        "email": ["email", "email id", "email address"],
    }

    def resolve(
        self,
        target: Union[str, Dict[str, Any], SemanticElement],
        observation: BrowserObservation,
        expected_role: Optional[str] = None,
        parent_context: str = "",
    ) -> ResolutionResult:
        """
        Resolves target into a grounded SemanticElement in the current observation.
        """
        if not target:
            return ResolutionResult(success=False, error="Target descriptor is empty")

        # 1. If target is already a SemanticElement, verify it belongs to observation
        if isinstance(target, SemanticElement):
            obs_el = observation.get_element_by_id(target.element_id)
            if obs_el:
                return ResolutionResult(
                    success=True,
                    element=obs_el,
                    element_id=obs_el.element_id,
                    confidence=1.0,
                    matched_by="exact_element",
                )
            return ResolutionResult(
                success=False,
                error=f"Element '{target.element_id}' is stale or not present in current observation",
            )

        # 2. Extract target string
        target_str = ""
        if isinstance(target, dict):
            target_str = str(target.get("element_id") or target.get("id") or target.get("target") or target.get("name") or "")
        else:
            target_str = str(target).strip()

        if not target_str:
            return ResolutionResult(success=False, error="Extracted target string is empty")

        # 3. Direct ID lookup: Check if target_str is an actual element_id in observation
        direct_el = observation.get_element_by_id(target_str)
        if direct_el:
            return ResolutionResult(
                success=True,
                element=direct_el,
                element_id=direct_el.element_id,
                confidence=1.0,
                matched_by="exact_id",
            )

        # Also check underlying semantic_dom if present
        if observation.semantic_dom:
            dom_el = observation.semantic_dom.get_element_by_id(target_str)
            if dom_el:
                return ResolutionResult(
                    success=True,
                    element=dom_el,
                    element_id=dom_el.element_id,
                    confidence=1.0,
                    matched_by="exact_id",
                )

        # If target_str looks like a synthetic element ID (e.g. e12, el_5, btask_...)
        # but wasn't found above, it is definitively STALE / INVENTED.
        if re.match(r"^(?:e\d+|el_\d+|btn_\d+|input_\d+|field_\d+)$", target_str, re.IGNORECASE):
            return ResolutionResult(
                success=False,
                error=f"Element ID '{target_str}' is stale or invented (not in current observation)",
            )

        # 4. Semantic matching against candidates in observation
        candidates: List[SemanticElement] = list(observation.interactive_elements)
        if not candidates and observation.semantic_dom:
            candidates = list(observation.semantic_dom.elements)

        if not candidates:
            return ResolutionResult(
                success=False,
                error="No interactive elements available in current observation to resolve target",
            )

        norm_target = target_str.lower().strip()
        # Clean common filler words
        clean_target = re.sub(r"\b(?:field|input|box|button|control|dropdown)\b", "", norm_target).strip()

        # Find which semantic family the target belongs to
        target_family_aliases: List[str] = [norm_target]
        if clean_target and clean_target not in target_family_aliases:
            target_family_aliases.append(clean_target)

        for family, aliases in self.SEMANTIC_ALIASES.items():
            if norm_target in aliases or clean_target in aliases or any(a in norm_target for a in aliases):
                for a in aliases:
                    if a not in target_family_aliases:
                        target_family_aliases.append(a)

        best_el: Optional[SemanticElement] = None
        best_score: float = 0.0
        best_match_by: str = ""

        input_roles = {"textbox", "combobox", "searchbox", "input"}
        button_roles = {"button", "link", "submit", "menuitem", "tab", "option", "checkbox", "radio", "gridcell"}
        select_roles = {"combobox", "listbox", "button", "option"}

        scored_hits: List[Any] = []
        for el in candidates:
            score = 0.0
            matched_via = ""

            role = (el.role or "").lower()
            name = (el.name or "").lower()
            label = (el.label or "").lower()
            placeholder = (el.placeholder or "").lower()
            text = (el.text or "").lower()
            aria_label = (el.attributes.get("aria-label") or "").lower()
            testid = (el.attributes.get("data-testid") or "").lower()
            attr_id = (el.attributes.get("id") or "").lower()
            attr_name = (el.attributes.get("name") or "").lower()

            # Filter by expected role if specified
            if expected_role:
                if expected_role == "combobox" and role not in select_roles and (el.tag or "").lower() not in ("select", "input"):
                    continue
                elif expected_role in input_roles and expected_role != "combobox" and role not in input_roles:
                    continue
                elif expected_role in button_roles and role not in button_roles:
                    continue

            # Check matches across aliases
            for alias in target_family_aliases:
                if not alias:
                    continue

                # 1. Exact match on accessible name, label, testid, placeholder
                if name and alias == name:
                    score = max(score, 0.98)
                    matched_via = "accessible_name_exact"
                elif label and alias == label:
                    score = max(score, 0.97)
                    matched_via = "label_exact"
                elif placeholder and alias == placeholder:
                    score = max(score, 0.95)
                    matched_via = "placeholder_exact"
                elif aria_label and alias == aria_label:
                    score = max(score, 0.95)
                    matched_via = "aria_label_exact"
                elif testid and alias == testid:
                    score = max(score, 0.94)
                    matched_via = "data_testid_exact"

                # 2. Substring match
                if score < 0.9:
                    if name and alias in name:
                        score = max(score, 0.88)
                        matched_via = "accessible_name_sub"
                    elif label and alias in label:
                        score = max(score, 0.87)
                        matched_via = "label_sub"
                    elif placeholder and alias in placeholder:
                        score = max(score, 0.85)
                        matched_via = "placeholder_sub"
                    elif text and alias in text:
                        score = max(score, 0.82)
                        matched_via = "text_sub"
                    elif aria_label and alias in aria_label:
                        score = max(score, 0.80)
                        matched_via = "aria_label_sub"
                    elif testid and alias in testid:
                        score = max(score, 0.79)
                        matched_via = "data_testid_sub"
                    elif attr_id and alias in attr_id:
                        score = max(score, 0.75)
                        matched_via = "id_sub"
                    elif attr_name and alias in attr_name:
                        score = max(score, 0.75)
                        matched_via = "name_sub"

            if parent_context and getattr(el, "parent_context", ""):
                p_low = parent_context.lower().strip()
                el_p = str(el.parent_context).lower()
                if p_low == el_p or p_low in el_p or el_p in p_low:
                    score = min(0.999, score + 0.04)

            if score >= 0.70:
                scored_hits.append((score, el, matched_via))

            if score > best_score:
                best_score = score
                best_el = el
                best_match_by = matched_via

        if best_el and best_score >= 0.70:
            # Fail loudly on ambiguous duplicate-label matches lacking element_id or parent_context tiebreak
            top_ties = [item for item in scored_hits if abs(item[0] - best_score) < 1e-6]
            if len(top_ties) > 1:
                tie_ids = [f"{item[1].element_id}({item[1].parent_context or item[1].frame_id})" for item in top_ties[:4]]
                return ResolutionResult(
                    success=False,
                    error=f"Ambiguous target '{target_str}': matched {len(top_ties)} identical candidates {tie_ids}; specify exact element_id or parent_context.",
                )
            logger.info(
                f"[SEMANTIC_RESOLVER] Resolved '{target_str}' -> element_id='{best_el.element_id}' "
                f"({best_el.name or best_el.label or best_el.role}) via {best_match_by} (confidence={best_score:.2f})"
            )
            return ResolutionResult(
                success=True,
                element=best_el,
                element_id=best_el.element_id,
                confidence=best_score,
                matched_by=best_match_by,
            )

        return ResolutionResult(
            success=False,
            error=f"Could not semantically resolve '{target_str}' to any element in current observation",
        )


_global_resolver: Optional[SemanticResolver] = None


def get_semantic_resolver() -> SemanticResolver:
    global _global_resolver
    if _global_resolver is None:
        _global_resolver = SemanticResolver()
    return _global_resolver


__all__ = [
    "ResolutionResult",
    "SemanticResolver",
    "get_semantic_resolver",
]
