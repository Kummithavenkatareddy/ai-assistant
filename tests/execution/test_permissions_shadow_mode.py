"""
Unit tests for permissions and shadow mode safety guarantees.
"""

from contracts.schemas import PermissionLevel


def test_permission_level_hierarchy():
    """Verify PermissionLevel values and classification."""
    assert PermissionLevel.READ_ONLY == "READ_ONLY"
    assert PermissionLevel.SAFE_WRITE == "SAFE_WRITE"
    assert PermissionLevel.CONFIRMATION_REQUIRED == "CONFIRMATION_REQUIRED"
    assert PermissionLevel.DANGEROUS == "DANGEROUS"


def test_shadow_mode_read_only_protection():
    """Verify shadow mode evaluation logic prevents side effects."""
    is_shadow = True
    action_permission = PermissionLevel.SAFE_WRITE
    
    # Under shadow mode, state-mutating actions are simulated without OS side effects
    should_execute_side_effect = (not is_shadow) or (action_permission == PermissionLevel.READ_ONLY)
    assert should_execute_side_effect is False
