import pytest
from unittest.mock import MagicMock, patch
from core.app_intelligence import AppIntelligence, AppResolver

class FakeResolver:
    def __init__(self, support_apps=None):
        self.support_apps = support_apps or {}
        self.launched = []

    def resolve_and_launch(self, app: str) -> bool:
        self.launched.append(app)
        return self.support_apps.get(app, False)

def test_direct_match():
    resolver = FakeResolver({"chrome": True})
    registry = {"chrome": {}}
    intent_map = {"browser": ["chrome"]}
    
    app_intel = AppIntelligence(resolver, registry, intent_map)
    res = app_intel.resolve_and_launch("chrome")
    
    assert res is True
    assert resolver.launched == ["chrome"]

def test_semantic_match_first_success():
    resolver = FakeResolver({"chrome": True, "edge": True})
    registry = {"chrome": {}, "edge": {}}
    intent_map = {"browser": ["chrome", "edge"]}
    
    app_intel = AppIntelligence(resolver, registry, intent_map)
    res = app_intel.resolve_and_launch("open browser please")
    
    assert res is True
    assert resolver.launched == ["chrome"]

def test_semantic_match_fallback_second():
    resolver = FakeResolver({"chrome": False, "edge": True})
    registry = {"chrome": {}, "edge": {}}
    intent_map = {"browser": ["chrome", "edge"]}
    
    app_intel = AppIntelligence(resolver, registry, intent_map)
    res = app_intel.resolve_and_launch("open browser please")
    
    assert res is True
    assert resolver.launched == ["chrome", "edge"]

def test_fuzzy_match():
    resolver = FakeResolver({"whatsapp": True})
    registry = {"whatsapp": {}, "chrome": {}}
    intent_map = {}
    
    app_intel = AppIntelligence(resolver, registry, intent_map)
    res = app_intel.resolve_and_launch("whats app")
    
    assert res is True
    assert resolver.launched == ["whatsapp"]

def test_fuzzy_match_no_match():
    resolver = FakeResolver({"whatsapp": True})
    registry = {"whatsapp": {}}
    intent_map = {}
    
    app_intel = AppIntelligence(resolver, registry, intent_map)
    res = app_intel.resolve_and_launch("something totally different")
    
    # "something totally different" does not match whatsapp, so it should fall back to direct resolver call with query
    assert res is False
    assert resolver.launched == ["something totally different"]

@patch("core.app_resolver.get_app_resolver")
def test_fuzzy_match_dynamic(mock_get_resolver):
    mock_resolver = MagicMock()
    mock_resolver.start_menu_cache = {
        "slack": "C:\\Path\\To\\Slack.lnk",
        "zoom": "C:\\Path\\To\\Zoom.lnk"
    }
    mock_get_resolver.return_value = mock_resolver
    
    resolver = FakeResolver({"slack": True})
    registry = {"chrome": {}}
    intent_map = {}
    
    app_intel = AppIntelligence(resolver, registry, intent_map)
    res = app_intel.resolve_and_launch("slak")
    
    assert res is True
    assert resolver.launched == ["slack"]
