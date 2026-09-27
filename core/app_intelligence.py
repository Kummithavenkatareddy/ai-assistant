from typing import Any
from logs.logger import logger

APP_INTENTS = {
    "browser": ["chrome", "edge"],
    "code editor": ["vscode"],
    "editor": ["vscode"],
    "chat app": ["whatsapp", "teams"],
    "music": ["spotify"],
    "notes": ["notepad"],
    "terminal": ["cmd"],
    "file manager": ["explorer"]
}

class AppResolver:
    """Delegates application launching to os-level launchers."""
    def resolve_and_launch(self, app: str) -> bool:
        from execution.drivers.desktop.app_actions import open_app
        res = open_app(app)
        return res.success if hasattr(res, 'success') else res


class AppIntelligence:
    """Smart app mapping, semantic intent resolution, and fuzzy spelling matcher."""
    def __init__(self, resolver, app_registry, intent_map):
        self.resolver = resolver
        self.app_registry = app_registry
        self.intent_map = intent_map

    def resolve_and_launch(self, query: str) -> bool:
        query = query.lower().strip()
        logger.info(f"[AppIntelligence] Resolving application request: '{query}'")

        # 1. Direct match
        if query in self.app_registry:
            logger.info(f"[AppIntelligence] Direct match found in registry: '{query}'")
            return self.resolver.resolve_and_launch(query)

        # 2. Semantic intent match
        for intent, apps in self.intent_map.items():
            if intent in query:
                logger.info(f"[AppIntelligence] Semantic intent matched: '{intent}' -> attempting {apps}")
                return self._try_apps(apps)

        # 3. Fuzzy matching (threshold >= 80)
        try:
            from rapidfuzz import process
            app_keys = list(self.app_registry.keys())
            
            # Dynamically include Start Menu shortcuts so fuzzy matching works for all installed apps
            try:
                from core.app_resolver import get_app_resolver
                dynamic_keys = list(get_app_resolver().start_menu_cache.keys())
                search_space = list(set(app_keys + dynamic_keys))
            except Exception:
                search_space = app_keys

            best = process.extractOne(query, search_space)
            if best and best[1] >= 80:
                matched_app = best[0]
                logger.info(f"[AppIntelligence] Fuzzy match found: '{query}' -> '{matched_app}' (score: {best[1]:.1f})")
                return self.resolver.resolve_and_launch(matched_app)
        except Exception as exc:
            logger.error(f"[AppIntelligence] Fuzzy matching error: {exc}")

        # 4. Fallback
        logger.info(f"[AppIntelligence] No intent or fuzzy match. Falling back directly to resolver: '{query}'")
        return self.resolver.resolve_and_launch(query)

    def _try_apps(self, apps) -> bool:
        for app in apps:
            if self.resolver.resolve_and_launch(app):
                return True
        return False
