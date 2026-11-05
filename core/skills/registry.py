"""
Declarative Skill Registry for Sam V2.
core/skills/registry.py

Provides centralized registration, lookup, and lifecycle management of skills.
"""

from __future__ import annotations
import threading
from typing import Dict, List, Optional, Any

from logs.logger import logger
from core.skills.schema import (
    SkillDefinition,
    PolicyRule,
    PolicyEffect,
    PolicyRiskLevel,
)


class SkillRegistry:
    """
    Authoritative registry of declarative skills.
    """

    _instance: Optional["SkillRegistry"] = None
    _lock = threading.RLock()

    def __init__(self) -> None:
        self._skills: Dict[str, SkillDefinition] = {}
        self._initialize_built_in_skills()

    @classmethod
    def get_instance(cls) -> "SkillRegistry":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._lock:
            cls._instance = None

    def register_skill(self, skill: SkillDefinition) -> None:
        """Registers or replaces a skill in the registry."""
        with self._lock:
            self._skills[skill.name] = skill
            logger.info(f"[SkillRegistry] Registered skill: '{skill.name}' ({len(skill.tools)} tools)")

    def get_skill(self, name: str) -> Optional[SkillDefinition]:
        """Retrieves a skill definition by name."""
        with self._lock:
            return self._skills.get(name)

    def list_skills(self, enabled_only: bool = False) -> List[SkillDefinition]:
        """Returns all registered skills, optionally filtered to enabled ones."""
        with self._lock:
            if enabled_only:
                return [s for s in self._skills.values() if s.enabled]
            return list(self._skills.values())

    def enable_skill(self, name: str) -> bool:
        """Enables a registered skill."""
        with self._lock:
            skill = self._skills.get(name)
            if skill:
                skill.enabled = True
                logger.info(f"[SkillRegistry] Enabled skill: '{name}'")
                return True
            return False

    def disable_skill(self, name: str) -> bool:
        """Disables a registered skill."""
        with self._lock:
            skill = self._skills.get(name)
            if skill:
                skill.enabled = False
                logger.info(f"[SkillRegistry] Disabled skill: '{name}'")
                return True
            return False

    def get_tools_for_skill(self, name: str) -> List[str]:
        """Returns tool names registered under a given skill."""
        with self._lock:
            skill = self._skills.get(name)
            if skill and skill.enabled:
                return list(skill.tools)
            return []

    def _initialize_built_in_skills(self) -> None:
        """Configures default built-in skills and base policy rules."""
        # 1. File Management Skill
        self._skills["files"] = SkillDefinition(
            name="files",
            description="Local file and directory reading, writing, and inspection.",
            tools=["files.list", "files.read", "files.write", "files.delete"],
            required_resources=["filesystem"],
            policy_rules=[
                PolicyRule(
                    rule_id="files_delete_require_confirmation",
                    action_pattern="files.delete",
                    effect=PolicyEffect.REQUIRE_CONFIRMATION,
                    risk_level=PolicyRiskLevel.DANGEROUS,
                    reason="Deleting files is an irreversible operation.",
                    priority=10,
                ),
            ],
            default_risk=PolicyRiskLevel.SAFE,
            enabled=True,
        )

        # 2. Terminal Execution Skill
        self._skills["terminal"] = SkillDefinition(
            name="terminal",
            description="Local command line execution.",
            tools=["terminal.execute"],
            required_resources=["terminal"],
            policy_rules=[
                PolicyRule(
                    rule_id="terminal_dangerous_deny",
                    action_pattern="terminal.execute",
                    effect=PolicyEffect.REQUIRE_CONFIRMATION,
                    risk_level=PolicyRiskLevel.DANGEROUS,
                    reason="Terminal execution requires capability evaluation.",
                    priority=20,
                ),
            ],
            default_risk=PolicyRiskLevel.MODERATE,
            enabled=True,
        )

        # 3. Spotify Skill
        self._skills["spotify"] = SkillDefinition(
            name="spotify",
            description="Spotify music playback and search controls.",
            tools=["spotify.open", "spotify.search", "spotify.play", "spotify.pause", "spotify.next"],
            required_resources=["SPOTIFY"],
            default_risk=PolicyRiskLevel.SAFE,
            enabled=True,
        )

        # 4. WhatsApp Skill
        self._skills["whatsapp"] = SkillDefinition(
            name="whatsapp",
            description="WhatsApp messaging and contact interaction.",
            tools=["whatsapp.open", "whatsapp.search_contact", "whatsapp.send_message"],
            required_resources=["WHATSAPP"],
            policy_rules=[
                PolicyRule(
                    rule_id="whatsapp_send_require_confirmation",
                    action_pattern="whatsapp.send_message",
                    effect=PolicyEffect.REQUIRE_CONFIRMATION,
                    risk_level=PolicyRiskLevel.MODERATE,
                    reason="Sending WhatsApp messages requires human confirmation.",
                    priority=10,
                ),
            ],
            default_risk=PolicyRiskLevel.SAFE,
            enabled=True,
        )


def get_skill_registry() -> SkillRegistry:
    return SkillRegistry.get_instance()


def reset_skill_registry() -> None:
    SkillRegistry.reset_instance()


__all__ = [
    "SkillRegistry",
    "get_skill_registry",
    "reset_skill_registry",
]

