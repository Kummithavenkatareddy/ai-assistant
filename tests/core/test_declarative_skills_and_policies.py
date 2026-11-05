"""
Unit and Integration Tests for Phase 8: Declarative Skills and Policies.
Verifies:
- SkillDefinition, PolicyRule, and PolicyEvaluationResult schemas.
- SkillRegistry registration, retrieval, and enablement lifecycle.
- PolicyEngine deterministic evaluation, priority ordering, conditions, and disabled skill enforcement.
"""

import pytest
from core.skills.schema import (
    SkillDefinition,
    PolicyRule,
    PolicyEffect,
    PolicyRiskLevel,
    PolicyEvaluationResult,
)
from core.skills.registry import SkillRegistry, reset_skill_registry
from core.skills.policy_engine import PolicyEngine


@pytest.fixture
def isolated_skills():
    """Provides an isolated SkillRegistry and PolicyEngine."""
    reset_skill_registry()
    registry = SkillRegistry()
    engine = PolicyEngine(registry=registry)
    yield registry, engine
    reset_skill_registry()


class TestSkillRegistry:
    """Verifies declarative skill registration and lifecycle."""

    def test_built_in_skills_loaded(self, isolated_skills):
        registry, _ = isolated_skills
        skills = registry.list_skills()
        names = {s.name for s in skills}
        assert "files" in names
        assert "terminal" in names
        assert "spotify" in names
        assert "whatsapp" in names

    def test_custom_skill_registration(self, isolated_skills):
        registry, _ = isolated_skills
        custom_skill = SkillDefinition(
            name="cloud_storage",
            description="Cloud blob store interactions",
            tools=["cloud.upload", "cloud.download"],
            required_resources=["NETWORK"],
            default_risk=PolicyRiskLevel.SAFE,
        )
        registry.register_skill(custom_skill)

        retrieved = registry.get_skill("cloud_storage")
        assert retrieved is not None
        assert retrieved.name == "cloud_storage"
        assert "cloud.upload" in registry.get_tools_for_skill("cloud_storage")

    def test_enable_and_disable_skill(self, isolated_skills):
        registry, _ = isolated_skills
        assert registry.get_skill("spotify").enabled is True

        disabled = registry.disable_skill("spotify")
        assert disabled is True
        assert registry.get_skill("spotify").enabled is False
        assert len(registry.get_tools_for_skill("spotify")) == 0

        enabled = registry.enable_skill("spotify")
        assert enabled is True
        assert registry.get_skill("spotify").enabled is True


class TestPolicyEngineEvaluation:
    """Verifies deterministic policy evaluation across operations, priorities, and conditions."""

    def test_built_in_policy_enforcement(self, isolated_skills):
        _, engine = isolated_skills

        # files.delete must require confirmation
        res_del = engine.evaluate_operation(tool_name="files.delete", arguments={"path": "C:\\logs.txt"})
        assert res_del.effect == PolicyEffect.REQUIRE_CONFIRMATION
        assert res_del.requires_confirmation is True
        assert res_del.is_allowed is True

        # files.list should be allowed
        res_list = engine.evaluate_operation(tool_name="files.list", arguments={"directory_path": "C:\\"})
        assert res_list.effect == PolicyEffect.ALLOW
        assert res_list.requires_confirmation is False
        assert res_list.is_allowed is True

    def test_disabled_skill_denies_execution(self, isolated_skills):
        registry, engine = isolated_skills
        registry.disable_skill("terminal")

        res = engine.evaluate_operation(tool_name="terminal.execute", arguments={"command": "dir"})
        assert res.effect == PolicyEffect.DENY
        assert res.is_allowed is False
        assert "disabled" in res.reason.lower()

    def test_conditional_rule_evaluation(self, isolated_skills):
        registry, engine = isolated_skills

        # Add conditional rule to files skill: block if filename contains "secret"
        files_skill = registry.get_skill("files")
        files_skill.policy_rules.insert(0, PolicyRule(
            rule_id="deny_secret_files",
            action_pattern="files.*",
            effect=PolicyEffect.DENY,
            risk_level=PolicyRiskLevel.DANGEROUS,
            reason="Access to secret files is prohibited.",
            condition=lambda args: "secret" in str(args.get("file_path", "")).lower(),
            priority=1,  # High priority
        ))

        # Accessing regular file allowed
        normal_eval = engine.evaluate_operation(tool_name="files.read", arguments={"file_path": "readme.txt"})
        assert normal_eval.effect == PolicyEffect.ALLOW

        # Accessing secret file denied
        secret_eval = engine.evaluate_operation(tool_name="files.read", arguments={"file_path": "company_secret.txt"})
        assert secret_eval.effect == PolicyEffect.DENY
        assert secret_eval.matched_rule_id == "deny_secret_files"

