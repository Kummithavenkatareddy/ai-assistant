"""
Declarative Policy Engine for Sam V2.
core/skills/policy_engine.py

Evaluates tool execution requests against declarative policies and safety constraints.
"""

from __future__ import annotations
import fnmatch
from typing import Dict, List, Optional, Any

from logs.logger import logger
from core.skills.schema import (
    PolicyEffect,
    PolicyRiskLevel,
    PolicyRule,
    PolicyEvaluationResult,
    SkillDefinition,
)
from core.skills.registry import SkillRegistry, get_skill_registry


class PolicyEngine:
    """
    Authoritative policy evaluation engine.
    Ensures that tool requests conform to declarative skill constraints before execution.
    """

    def __init__(self, registry: Optional[SkillRegistry] = None):
        self.registry = registry or get_skill_registry()

    def evaluate_operation(
        self,
        tool_name: str,
        operation: str = "",
        arguments: Optional[Dict[str, Any]] = None,
        context: Optional[Dict[str, Any]] = None,
    ) -> PolicyEvaluationResult:
        """
        Evaluates a tool operation against registered skills and policies.
        
        Args:
            tool_name: Canonical tool name (e.g. "files.delete", "terminal.execute")
            operation: Sub-operation if applicable
            arguments: Tool arguments dictionary
            context: Additional runtime context
            
        Returns:
            PolicyEvaluationResult detailing ALLOW, REQUIRE_CONFIRMATION, or DENY.
        """
        args = arguments or {}
        ctx = context or {}

        # 1. Resolve which skill owns this tool
        owning_skill: Optional[SkillDefinition] = None
        for skill in self.registry.list_skills():
            if tool_name in skill.tools:
                owning_skill = skill
                break

        # Fallback resolution by tool prefix (e.g. "files" in "files.read")
        if owning_skill is None and "." in tool_name:
            prefix = tool_name.split(".")[0]
            owning_skill = self.registry.get_skill(prefix)

        # If skill is explicitly registered and disabled -> DENY
        if owning_skill is not None and not owning_skill.enabled:
            return PolicyEvaluationResult(
                effect=PolicyEffect.DENY,
                risk_level=PolicyRiskLevel.DANGEROUS,
                reason=f"Skill '{owning_skill.name}' is currently disabled.",
                matched_rule_id="skill_disabled_guard",
            )

        # 2. Collect applicable policy rules from skill and globals
        candidate_rules: List[PolicyRule] = []
        if owning_skill is not None:
            candidate_rules.extend(owning_skill.policy_rules)

        # Sort candidate rules by priority (ascending: lower number = higher precedence)
        candidate_rules.sort(key=lambda r: r.priority)

        # 3. Evaluate candidate rules
        for rule in candidate_rules:
            # Check pattern match
            if fnmatch.fnmatch(tool_name, rule.action_pattern) or (
                operation and fnmatch.fnmatch(operation, rule.action_pattern)
            ):
                # Check condition if defined
                if rule.condition is not None:
                    try:
                        matches_condition = rule.condition(args)
                    except Exception as cond_err:
                        logger.warning(f"[PolicyEngine] Error evaluating condition on rule '{rule.rule_id}': {cond_err}")
                        matches_condition = False
                    if not matches_condition:
                        continue

                # Rule matches!
                return PolicyEvaluationResult(
                    effect=rule.effect,
                    risk_level=rule.risk_level,
                    reason=rule.reason or f"Matched policy rule '{rule.rule_id}'",
                    matched_rule_id=rule.rule_id,
                )

        # 4. Default policy fallback based on skill default risk
        default_risk = owning_skill.default_risk if owning_skill else PolicyRiskLevel.SAFE
        if default_risk == PolicyRiskLevel.DANGEROUS:
            return PolicyEvaluationResult(
                effect=PolicyEffect.REQUIRE_CONFIRMATION,
                risk_level=default_risk,
                reason=f"Default policy for dangerous tool '{tool_name}' requires confirmation.",
                matched_rule_id="default_dangerous_fallback",
            )

        return PolicyEvaluationResult(
            effect=PolicyEffect.ALLOW,
            risk_level=default_risk,
            reason=f"Permitted by default policy for '{tool_name}'.",
            matched_rule_id="default_allow",
        )


__all__ = ["PolicyEngine"]

