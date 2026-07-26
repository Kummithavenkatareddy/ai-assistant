import pytest
from unittest.mock import patch, MagicMock
from automation.desktop_automation_router import (
    AutomationAction,
    ActionResult,
    AutomationContext,
    AutomationCapability,
    AutomationRegistry,
    DesktopAutomationRouter,
    ExecutionCoordinator
)
from automation.uia_capability import UIAutomationCapability
from automation.vision_capability import VisionAutomationCapability


@pytest.fixture(autouse=True)
def restore_registry():
    # Save original capabilities and cache states
    orig = list(AutomationRegistry._capabilities)
    orig_uia_checked = UIAutomationCapability._checked
    orig_uia_health = UIAutomationCapability._health
    
    yield
    
    # Restore original capabilities and cache states
    AutomationRegistry._capabilities = orig
    UIAutomationCapability._checked = orig_uia_checked
    UIAutomationCapability._health = orig_uia_health


# ── Registry and Discovery Tests ───────────────────────────────────────────


def test_registry_registration_and_reset():
    AutomationRegistry.reset()
    assert len(AutomationRegistry.get_all_capabilities()) == 0

    class MockCap(AutomationCapability):
        @property
        def priority(self) -> int:
            return 10
        def supports(self, action, context) -> bool:
            return True
        def confidence(self, action, context) -> float:
            return 1.0
        def execute(self, action, context) -> ActionResult:
            return ActionResult("SUCCESS")
        def get_health(self) -> str:
            return "AVAILABLE"

    cap = MockCap()
    AutomationRegistry.register(cap)
    assert len(AutomationRegistry.get_all_capabilities()) == 1
    assert AutomationRegistry.get_all_capabilities()[0] == cap

    # Re-registering same class type is skipped
    AutomationRegistry.register(MockCap())
    assert len(AutomationRegistry.get_all_capabilities()) == 1


# ── Router Selection and Priority Ranking ────────────────────────────────────

def test_router_sorting_and_filtering():
    AutomationRegistry.reset()

    class LowPriorityCap(AutomationCapability):
        @property
        def priority(self) -> int:
            return 10
        def supports(self, action, context) -> bool:
            return True
        def confidence(self, action, context) -> float:
            return 0.9
        def execute(self, action, context) -> ActionResult:
            return ActionResult("SUCCESS")
        def get_health(self) -> str:
            return "AVAILABLE"

    class HighPriorityCap(AutomationCapability):
        @property
        def priority(self) -> int:
            return 100
        def supports(self, action, context) -> bool:
            return True
        def confidence(self, action, context) -> float:
            return 0.5
        def execute(self, action, context) -> ActionResult:
            return ActionResult("SUCCESS")
        def get_health(self) -> str:
            return "AVAILABLE"

    class DisabledCap(AutomationCapability):
        @property
        def priority(self) -> int:
            return 200
        def supports(self, action, context) -> bool:
            return True
        def confidence(self, action, context) -> float:
            return 1.0
        def execute(self, action, context) -> ActionResult:
            return ActionResult("SUCCESS")
        def get_health(self) -> str:
            return "DISABLED"

    low = LowPriorityCap()
    high = HighPriorityCap()
    disabled = DisabledCap()

    AutomationRegistry.register(low)
    AutomationRegistry.register(high)
    AutomationRegistry.register(disabled)

    router = DesktopAutomationRouter()
    action = AutomationAction(action_type="click_element", target="Submit")
    context = AutomationContext()

    selected = router.select_capabilities(action, context)
    
    # Disabled strategy should be filtered out
    assert disabled not in selected
    # Priority takes absolute preference (HighPriorityCap priority=100 > LowPriorityCap priority=10)
    assert len(selected) == 2
    assert selected[0] == high
    assert selected[1] == low


# ── Execution Coordinator Fallback Flow ──────────────────────────────────────

def test_coordinator_fallback_chain():
    AutomationRegistry.reset()

    class FlakyCapability(AutomationCapability):
        @property
        def priority(self) -> int:
            return 100
        def supports(self, action, context) -> bool:
            return True
        def confidence(self, action, context) -> float:
            return 1.0
        def execute(self, action, context) -> ActionResult:
            return ActionResult("FAILED", failure_reason="Simulated hardware timeout.")
        def get_health(self) -> str:
            return "AVAILABLE"

    class FallbackCapability(AutomationCapability):
        @property
        def priority(self) -> int:
            return 10
        def supports(self, action, context) -> bool:
            return True
        def confidence(self, action, context) -> float:
            return 0.8
        def execute(self, action, context) -> ActionResult:
            return ActionResult("SUCCESS", verification_status="Visual fallback verification succeeded.")
        def get_health(self) -> str:
            return "AVAILABLE"

    flaky = FlakyCapability()
    fallback = FallbackCapability()

    AutomationRegistry.register(flaky)
    AutomationRegistry.register(fallback)

    action = AutomationAction(action_type="input_text", target="TextBox", text="hello")
    coordinator = ExecutionCoordinator()

    res = coordinator.execute_action(action)
    
    # Should automatically fall back and succeed via FallbackCapability
    assert res.status == "SUCCESS"
    assert "Visual fallback verification" in res.verification_status


# ── UI Automation Health Caching and Scoring ────────────────────────────────

def test_uia_caching_and_disabled_health():
    # If comtypes fails, UIA capability should mark itself DISABLED and cache it
    cap = UIAutomationCapability()
    
    with patch("comtypes.client.CreateObject", side_effect=Exception("COM registry failure")):
        health = cap.get_health()
        assert health == "DISABLED"
        assert cap.get_health() == "DISABLED" # Cached status


def test_uia_matching_scoring():
    cap = UIAutomationCapability()
    
    # Mock UIA element properties
    mock_el = MagicMock()
    mock_el.GetCurrentPropertyValue.side_effect = lambda prop_id: {
        30011: "btn_save", # AutomationId
        30005: "Save Button", # Name
        30003: 50000 # ControlType (Button)
    }.get(prop_id)

    # 1. Exact ID Match (highest score)
    score_id = cap._score_element(mock_el, "btn_save")
    # 2. Exact Name Match
    score_name = cap._score_element(mock_el, "Save Button")
    # 3. Substring Name Match
    score_sub = cap._score_element(mock_el, "Save")
    # 4. Control type mismatch penalty
    score_mismatch = cap._score_element(mock_el, "btn_save", target_ctrl_type=50004) # target Edit type

    assert score_id > score_name
    assert score_name > score_sub
    assert score_mismatch < 0.0


# ── Action Model and Context Assembly ───────────────────────────────────────

def test_action_and_context_construction():
    action = AutomationAction("click", target="Submit", application="Chrome")
    assert action.action_type == "click"
    assert action.application == "chrome"
    assert action.action_id.startswith("act_")

    context = AutomationContext()
    # Should safely construct default values even if running headless/tests
    assert hasattr(context, "hwnd")
    assert hasattr(context, "window_title")
    assert hasattr(context, "process_name")
