"""
Declarative Skill and Policy Schemas for Sam V2.
core/skills/schema.py

Defines the structure for extensible, declarative skills, capability constraints,
and deterministic security policy rules.
"""

from __future__ import annotations
from enum import Enum
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any, Callable


class PolicyEffect(str, Enum):
    ALLOW = "ALLOW"
    REQUIRE_CONFIRMATION = "REQUIRE_CONFIRMATION"
    DENY = "DENY"


class PolicyRiskLevel(str, Enum):
    SAFE = "SAFE"
    MODERATE = "MODERATE"
    DANGEROUS = "DANGEROUS"


@dataclass
class PolicyRule:
    """
    Deterministic rule evaluated against planned tool invocations.
    """
    rule_id: str
    action_pattern: str  # e.g. "files.delete", "terminal.*", "*"
    effect: PolicyEffect
    risk_level: PolicyRiskLevel = PolicyRiskLevel.MODERATE
    reason: str = ""
    condition: Optional[Callable[[Dict[str, Any]], bool]] = None
    priority: int = 100  # Lower number = higher priority


@dataclass
class SkillDefinition:
    """
    Declarative skill bundle containing tool capabilities, resource constraints,
    and associated security policies.
    """
    name: str
    description: str
    tools: List[str] = field(default_factory=list)
    required_resources: List[str] = field(default_factory=list)
    policy_rules: List[PolicyRule] = field(default_factory=list)
    default_risk: PolicyRiskLevel = PolicyRiskLevel.SAFE
    enabled: bool = True
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class PolicyEvaluationResult:
    """
    Structured outcome of evaluating an operation against registered policies.
    """
    effect: PolicyEffect
    risk_level: PolicyRiskLevel
    reason: str
    matched_rule_id: Optional[str] = None
    is_allowed: bool = True
    requires_confirmation: bool = False

    def __post_init__(self):
        self.is_allowed = (self.effect != PolicyEffect.DENY)
        self.requires_confirmation = (self.effect == PolicyEffect.REQUIRE_CONFIRMATION)


__all__ = [
    "PolicyEffect",
    "PolicyRiskLevel",
    "PolicyRule",
    "SkillDefinition",
    "PolicyEvaluationResult",
]

