"""
Canonical Tool Registry for Sam V2.
Migrated to execution/tools/registry.py during Phase E7.
"""

import importlib
import threading
from typing import Callable, Dict, List, Optional
from execution.tools.base import BaseTool
from contracts.schemas import ToolSchema


class ToolRegistryError(Exception):
    """Base exception for tool registry errors."""
    pass


class DuplicateToolError(ToolRegistryError):
    """Raised when registering a tool with a name that is already registered."""
    pass


class ToolNotFoundError(ToolRegistryError):
    """Raised when a requested tool is not found."""
    pass


class ToolRegistry:
    """
    Central registry for all tool implementations in Sam V2.
    
    Provides deterministic registration, duplicate rejection, safe lookups,
    and schema extraction for planning and execution.
    """

    def __init__(self, *, wire_global_defaults: bool = True) -> None:
        self._tools: Dict[str, BaseTool] = {}
        self._lock = threading.RLock()
        if wire_global_defaults:
            _wire_approval_defaults_bridge()

    def register(self, tool: BaseTool, overwrite: bool = False) -> None:
        """
        Register a tool instance.
        
        Raises DuplicateToolError if a tool with the same name exists and overwrite is False.
        """
        if not isinstance(tool, BaseTool):
            raise TypeError(f"Expected instance of BaseTool, got {type(tool).__name__}")
        
        with self._lock:
            if tool.name in self._tools and not overwrite:
                raise DuplicateToolError(
                    f"Tool '{tool.name}' is already registered in ToolRegistry. "
                    "Duplicate tool names are rejected deterministically."
                )
            self._tools[tool.name] = tool

    def unregister(self, name: str) -> bool:
        """
        Unregister a tool by name. Returns True if removed, False if not found.
        """
        with self._lock:
            if name in self._tools:
                del self._tools[name]
                return True
            return False

    # Canonical alias mapping from logical actions to registered tool names
    ALIAS_MAP: Dict[str, str] = {
        "open_app": "desktop.open_app",
        "launch_app": "desktop.open_app",
        "focus_window": "desktop.window_control",
        "close_window": "desktop.window_control",
        "maximize_window": "desktop.window_control",
        "minimize_window": "desktop.window_control",
        "restore_window": "desktop.window_control",
        "media_control": "desktop.media_control",
        "spotify_search": "spotify.search",
        "spotify_select_result": "spotify.select_result",
        "spotify_play": "spotify.play",
        "spotify_shortcut": "spotify.shortcut",
        "spotify_next": "spotify.shortcut",
        "spotify_prev": "spotify.shortcut",
        "spotify_previous": "spotify.shortcut",
        "spotify_pause": "spotify.shortcut",
        "spotify_resume": "spotify.shortcut",
        "browser_open": "browser.open",
        "perform_web_task": "browser.perform_web_task",
        "browser_search": "browser.search",
        "browser_click": "browser.click",
        "click_element": "browser.click",
        "click": "browser.click",
        "browser_select": "browser.select",
        "browser_type": "browser.type",
        "browser_input": "browser.type",
        "input_text": "browser.type",
        "type_text": "browser.type",
        "search_buses": "browser.search_buses",
        "extract_results": "browser.extract_results",
        "normalize_results": "browser.extract_results",
        "return_results": "browser.extract_results",
        "weather_query": "weather.query",
        "get_weather": "weather.query",
        "query_weather": "weather.query",
        "return_weather": "weather.query",
        "whatsapp_send": "whatsapp.send_message",
        "whatsapp_send_message": "whatsapp.send_message",
        "whatsapp_search": "whatsapp.search_contact",
        "whatsapp_search_contact": "whatsapp.search_contact",
        "whatsapp_read": "whatsapp.read_messages",
        "whatsapp_read_messages": "whatsapp.read_messages",
        "whatsapp_read_recent": "whatsapp.read_messages",
        "terminal_run": "terminal.execute",
        "terminal_execute": "terminal.execute",
        "git_inspect": "terminal.git_inspect",
        "git_status": "terminal.git_inspect",
        "project_status": "terminal.git_inspect",
        "discover_project": "files.discover_project",
        "find_project": "files.discover_project",
        "spotify_current_track": "spotify.shortcut",
        "spotify_restart": "spotify.shortcut",
        "whatsapp_summarize": "whatsapp.read_messages",
        "whatsapp_reply": "whatsapp.send_message",
        "vscode_open": "vscode.open_workspace",
        "vscode_open_workspace": "vscode.open_workspace",
    }

    def get(self, name: str) -> Optional[BaseTool]:
        """
        Retrieve a tool by name (or canonical action alias), or None if not found.
        """
        with self._lock:
            tool = self._tools.get(name)
            if tool is not None:
                return tool
            mapped = self.ALIAS_MAP.get(name)
            if mapped:
                return self._tools.get(mapped)
            return None

    def contains(self, name: str) -> bool:
        """
        Check if a tool name (or alias) is registered.
        """
        with self._lock:
            return name in self._tools or (name in self.ALIAS_MAP and self.ALIAS_MAP[name] in self._tools)

    def list_tools(self) -> List[BaseTool]:
        """
        List all currently registered tools in alphabetical order.
        """
        with self._lock:
            return [self._tools[k] for k in sorted(self._tools.keys())]

    def availability_status(self, name: str) -> tuple[bool, str]:
        """Return `(is_available, reason)` for a registered tool or alias."""
        tool = self.get(name)
        if tool is None:
            return False, f"Tool '{name}' is not registered."
        checker = getattr(tool, "is_available", None)
        if callable(checker):
            try:
                res = checker()
                if isinstance(res, tuple) and len(res) >= 2:
                    return bool(res[0]), str(res[1])
            except Exception as err:
                return False, f"Availability check failed: {err}"
        return True, "available"

    def list_executable_tools(self, *, include_unavailable: bool = False) -> List[BaseTool]:
        """List registered tools filtered cleanly to currently available executable tools."""
        from contracts.tool import check_tool_availability

        all_tools = self.list_tools()
        if include_unavailable:
            return all_tools
        executable: List[BaseTool] = []
        for tool in all_tools:
            ok, _ = check_tool_availability(tool)
            if ok:
                executable.append(tool)
        return executable

    def select_relevant_tools(
        self,
        goal: str,
        *,
        include_unavailable: bool = False,
        max_tools: int = 12,
    ) -> List[BaseTool]:
        """
        Task-relevant capability discovery over currently executable tools.
        Applies stopword filtering, domain-synonym expansion, and balanced
        per-domain ranking so single- and cross-domain goals achieve high recall
        without inflating prompt size.
        """
        pool = self.list_executable_tools(include_unavailable=include_unavailable)
        if not goal or len(pool) <= max_tools:
            return pool

        import re
        _stopwords = {
            "a", "an", "and", "at", "by", "check", "do", "for", "from", "get", "i",
            "in", "into", "is", "it", "me", "my", "of", "on", "or", "please", "run",
            "the", "then", "this", "that", "to", "use", "using", "via", "with",
        }
        _domain_synonyms = {
            "weather": {"weather", "forecast", "temperature", "climate", "rain", "humidity"},
            "files": {"file", "files", "save", "read", "write", "create", "delete", "move", "rename", "folder", "directory", "note", "notes", "txt", "json", "md", "project", "projects", "repo", "repository", "git", "discover", "workspace", "codebase"},
            "whatsapp": {"whatsapp", "message", "messages", "chat", "contact", "send", "reply", "respond", "unread", "summarize", "latest", "recent"},
            "spotify": {"spotify", "music", "song", "songs", "track", "play", "playlist", "audio", "pause", "resume", "skip", "next", "previous", "album", "artist", "playing", "restart", "volume"},
            "terminal": {"terminal", "shell", "cmd", "powershell", "bash", "command", "pytest", "script", "git", "branch", "commit", "diff", "staged", "unstaged", "status", "repo", "repository", "project", "changes"},
            "browser": {"browser", "chrome", "edge", "web", "website", "url", "search", "bus", "buses", "click", "page"},
            "vscode": {"vscode", "code", "workspace", "ide", "editor"},
            "desktop": {"desktop", "app", "application", "window", "notepad", "calculator", "media"},
            "antigravity": {"antigravity", "agy", "diagnostics"},
            "reference": {"reference", "artifact", "record", "inspect"},
        }
        raw_tokens = set(re.findall(r"[a-z0-9_]+", goal.lower()))
        tokens = {tok for tok in raw_tokens if len(tok) > 1 and tok not in _stopwords}
        if not tokens:
            return pool[:max_tools]

        matched_domains = set()
        for dom_key, syns in _domain_synonyms.items():
            if tokens & syns:
                matched_domains.add(dom_key)

        scored: List[tuple[int, str, str, BaseTool]] = []
        for t in pool:
            dom = str(getattr(t, "capability_domain", "") or t.name.split(".")[0]).lower()
            name_toks = {w for w in re.findall(r"[a-z0-9_]+", t.name.lower()) if w not in _stopwords}
            desc_toks = {w for w in re.findall(r"[a-z0-9_]+", str(t.description or "").lower()) if w not in _stopwords}
            schema_params = getattr(getattr(t, "input_schema", None), "parameters", {}) or {}
            param_toks = {str(k).lower() for k in schema_params.keys()} - _stopwords

            score = (
                (6 if dom in matched_domains else 0)
                + len(tokens & name_toks) * 5
                + len(tokens & param_toks) * 2
                + len(tokens & desc_toks) * 2
            )
            scored.append((score, dom, t.name, t))

        positives = [item for item in scored if item[0] > 0]
        if not positives:
            return pool[:max_tools]
        positives.sort(key=lambda x: (-x[0], x[2]))

        # Reserve top representatives across each matched domain first, then fill by score
        selected: List[BaseTool] = []
        seen_names = set()
        if len(matched_domains) > 1:
            per_dom_cap = max(2, max_tools // max(1, len(matched_domains)))
            dom_counts: Dict[str, int] = {}
            for _sc, dom, tname, t in positives:
                if dom in matched_domains and dom_counts.get(dom, 0) < per_dom_cap:
                    selected.append(t)
                    seen_names.add(tname)
                    dom_counts[dom] = dom_counts.get(dom, 0) + 1
                if len(selected) >= max_tools:
                    break

        for _sc, _dom, tname, t in positives:
            if tname not in seen_names:
                selected.append(t)
                seen_names.add(tname)
            if len(selected) >= max_tools:
                break
        return selected

    def get_schema(self, name: str) -> Optional[ToolSchema]:
        """
        Retrieve the input schema for a registered tool.
        """
        tool = self.get(name)
        if tool:
            return tool.input_schema
        return None

    def clear(self) -> None:
        """Clear all registered tools."""
        with self._lock:
            self._tools.clear()


_DEFAULT_REGISTRY: Optional[ToolRegistry] = None
_REGISTRY_LOCK = threading.RLock()
_TOOL_REGISTRY_FACTORY: Optional[Callable[[], ToolRegistry]] = None


def register_tool_registry_factory(factory: Optional[Callable[[], ToolRegistry]]) -> None:
    """Registers the canonical capability tool-registry factory (owned by bootstrap/)."""
    global _TOOL_REGISTRY_FACTORY
    with _REGISTRY_LOCK:
        _TOOL_REGISTRY_FACTORY = factory


def _resolve_default_registry_factory() -> Callable[[], ToolRegistry]:
    if _TOOL_REGISTRY_FACTORY is not None:
        return _TOOL_REGISTRY_FACTORY
    # Late dynamic fallback for standalone tests that invoke get_tool_registry() before bootstrap.
    cap_mod = importlib.import_module("bootstrap.capabilities")
    return cap_mod.create_default_tool_registry


def get_tool_registry() -> ToolRegistry:
    """
    Returns the canonical process-wide ToolRegistry singleton,
    populated with default built-in tool adapters if not yet initialized.
    """
    global _DEFAULT_REGISTRY
    with _REGISTRY_LOCK:
        if _DEFAULT_REGISTRY is None:
            _DEFAULT_REGISTRY = _resolve_default_registry_factory()()
        return _DEFAULT_REGISTRY


def create_default_tool_registry_via_factory(*, wire_global_defaults: bool = True) -> ToolRegistry:
    """Build a fresh ToolRegistry via the registered bootstrap capability factory."""
    return _resolve_default_registry_factory()(wire_global_defaults=wire_global_defaults)


def build_tool_defaults_resolver(registry: ToolRegistry):
    """Return a runtime-local callable resolving default parameters from ``registry``."""
    def _resolve(tool_name: str) -> Dict[str, object]:
        tool = registry.get(tool_name)
        if tool is None or getattr(tool, "input_schema", None) is None:
            return {}
        return {
            p_name: p_def.default
            for p_name, p_def in (tool.input_schema.parameters or {}).items()
            if getattr(p_def, "default", None) is not None
        }
    return _resolve


def _resolve_tool_schema_defaults(tool_name: str) -> Dict[str, object]:
    """Return omitted optional parameter defaults from the active or default ToolRegistry."""
    reg = _DEFAULT_REGISTRY
    tool = reg.get(tool_name) if reg is not None else None
    if tool is None:
        tool = _resolve_default_registry_factory()().get(tool_name)
    if tool is None or getattr(tool, "input_schema", None) is None:
        return {}
    return {
        p_name: p_def.default
        for p_name, p_def in (tool.input_schema.parameters or {}).items()
        if getattr(p_def, "default", None) is not None
    }


def _wire_approval_defaults_bridge() -> None:
    """Expose registry schema defaults to ApprovalManager without importing execution in security/."""
    try:
        from security.approval_manager import register_tool_defaults_resolver
        register_tool_defaults_resolver(_resolve_tool_schema_defaults)
    except Exception:
        pass


def set_tool_registry(registry: Optional[ToolRegistry]) -> None:
    """Binds or clears the process-wide ToolRegistry singleton (used by bootstrap)."""
    global _DEFAULT_REGISTRY
    with _REGISTRY_LOCK:
        _DEFAULT_REGISTRY = registry
        _wire_approval_defaults_bridge()


def reset_tool_registry() -> None:
    """Resets the process-wide ToolRegistry singleton (for clean test isolation)."""
    global _DEFAULT_REGISTRY
    with _REGISTRY_LOCK:
        _DEFAULT_REGISTRY = None


__all__ = [
    "ToolRegistry",
    "ToolRegistryError",
    "DuplicateToolError",
    "ToolNotFoundError",
    "get_tool_registry",
    "create_default_tool_registry_via_factory",
    "register_tool_registry_factory",
    "build_tool_defaults_resolver",
    "set_tool_registry",
    "reset_tool_registry",
]
