import os
import json
import shutil
import threading
import winreg
from typing import Optional, Dict, List, Tuple
from logs.logger import logger

try:
    from rapidfuzz import fuzz, process
    HAS_RAPIDFUZZ = True
except ImportError:
    import difflib
    fuzz = None  # type: ignore
    HAS_RAPIDFUZZ = False

# Mappings of colloquial aliases to canonical app keys
ALIASES: Dict[str, str] = {
    "whats app": "whatsapp",
    "wa": "whatsapp",
    "google chrome": "chrome",
    "vs code": "vscode",
    "code": "vscode",
    "visual studio code": "vscode",
    "terminal": "cmd",
    "command prompt": "cmd",
    "powershell": "powershell",
    "calculator": "calculator",
    "calc": "calculator",
    "notepad": "notepad",
    "spotify": "spotify",
    "file explorer": "file_explorer",
    "explorer": "file_explorer",
    "paint": "paint",
    "mspaint": "paint",
    "word": "word",
    "winword": "word",
    "excel": "excel",
    "powerpoint": "powerpoint",
    "powerpnt": "powerpoint"
}

# UWP protocol launcher URI mapping
UWP_PROTOCOLS: Dict[str, str] = {
    "whatsapp": "whatsapp:",
    "spotify": "spotify:",
    "calculator": "calculator:"
}


def normalize_app_target(query: str) -> str:
    """Normalizes spoken/transcribed application targets (strips quotes and trailing sentence punctuation)."""
    raw = (query or "").strip().strip("\"'").strip()
    if not raw:
        return ""
    low = raw.lower()
    if low.endswith(".exe") or "\\" in raw or "/" in raw:
        return raw
    return raw.rstrip(".!?,;:").strip().strip("\"'").strip()


class AppResolver:
    """Centralized service for resolving natural language app requests to paths/protocols on Windows."""
    
    def __init__(self, config_dir: str = "config") -> None:
        self.config_dir = config_dir
        self.apps_json_path = os.path.join(config_dir, "apps.json")
        self.apps_config: Dict[str, Dict] = {}
        self.start_menu_cache: Dict[str, str] = {}
        self._cache_lock = threading.Lock()
        
        # Load apps.json configuration
        self.load_apps_config()
        
        # Start background scan of Start Menu shortcuts
        self._scan_thread = threading.Thread(target=self._scan_start_menu_shortcuts, daemon=True, name="StartMenuScanThread")
        self._scan_thread.start()

    def load_apps_config(self) -> None:
        try:
            if os.path.exists(self.apps_json_path):
                with open(self.apps_json_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.apps_config = data.get("apps", {})
                logger.info(f"[AppResolver] Loaded apps configuration: {list(self.apps_config.keys())}")
            else:
                logger.warning(f"[AppResolver] Apps config file not found: {self.apps_json_path}")
        except Exception as exc:
            logger.error(f"[AppResolver] Failed to load apps config: {exc}")

    def _scan_start_menu_shortcuts(self) -> None:
        """Background thread worker to recursively scan Start Menu directories for .lnk files."""
        logger.info("[AppResolver] Start Menu background scanning started...")
        temp_cache: Dict[str, str] = {}
        paths = []
        
        # User Start Menu
        appdata = os.environ.get("APPDATA")
        if appdata:
            paths.append(os.path.join(appdata, "Microsoft", "Windows", "Start Menu", "Programs"))
            
        # System Start Menu
        programdata = os.environ.get("ProgramData")
        if programdata:
            paths.append(os.path.join(programdata, "Microsoft", "Windows", "Start Menu", "Programs"))
        else:
            paths.append("C:\\ProgramData\\Microsoft\\Windows\\Start Menu\\Programs")
            
        for base_path in paths:
            if not os.path.exists(base_path):
                continue
            for root, _, files in os.walk(base_path):
                for file in files:
                    if file.lower().endswith(".lnk"):
                        name_without_ext = os.path.splitext(file)[0].lower().strip()
                        full_path = os.path.join(root, file)
                        if name_without_ext not in temp_cache:
                            temp_cache[name_without_ext] = full_path
                            
        with self._cache_lock:
            self.start_menu_cache = temp_cache
        logger.info(f"[AppResolver] Start Menu scan complete. Cached {len(self.start_menu_cache)} shortcuts.")

    def get_registry_path(self, app_key: str) -> Optional[str]:
        """Resolves target app executable path from Windows Registry App Paths."""
        # Map simple keys to executable names if known
        exe_mapping = {
            "chrome": "chrome.exe",
            "vscode": "Code.exe",
            "spotify": "Spotify.exe",
            "whatsapp": "WhatsApp.exe",
            "notepad": "notepad.exe",
            "calculator": "calc.exe",
            "paint": "mspaint.exe",
            "excel": "EXCEL.EXE",
            "word": "WINWORD.EXE",
            "powerpoint": "POWERPNT.EXE"
        }
        exe_name = exe_mapping.get(app_key.lower(), app_key)
        if not exe_name.lower().endswith(".exe"):
            exe_name += ".exe"
            
        for hkey in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            reg_path = f"SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\{exe_name}"
            try:
                with winreg.OpenKey(hkey, reg_path) as key:
                    val, _ = winreg.QueryValueEx(key, "")
                    if val:
                        # Clean quotes if any
                        val = val.strip('"')
                        if os.path.exists(val):
                            return val
            except OSError:
                continue
        return None

    def is_known_app(self, query: str) -> bool:
        """Returns True only when query deterministically maps to a desktop app (never fuzzy web phrases)."""
        norm_query = normalize_app_target(query)
        q_clean = norm_query.lower().strip()
        if not q_clean:
            return False
        canon = ALIASES.get(q_clean, q_clean)
        if canon in self.apps_config or canon in UWP_PROTOCOLS or q_clean in ALIASES:
            return True
        if self.get_registry_path(canon):
            return True
        with self._cache_lock:
            if q_clean in self.start_menu_cache or canon in self.start_menu_cache:
                return True
        if shutil.which(canon) or shutil.which(f"{canon}.exe"):
            return True
        return False

    def resolve(self, query: str) -> Tuple[Optional[str], float, str]:
        """
        Resolves query to execution target (path, protocol URI, or command) and returns:
        (resolved_target, confidence_score, resolution_method)
        """
        norm_query = normalize_app_target(query)
        query_clean = norm_query.lower().strip()
        logger.info(f"[AppResolver] Resolving: '{query}' (normalized='{query_clean}')")

        if query_clean not in ("chrome", "google chrome", "edge", "microsoft edge", "msedge"):
            try:
                from capabilities.browser.url_normalizer import is_browser_target_hint
                if is_browser_target_hint(norm_query):
                    logger.info(f"[AppResolver] Rejecting web/browser target '{norm_query}' from desktop resolution.")
                    return None, 0.0, "rejected_web_target"
            except Exception:
                pass

        # 1. Alias Match
        alias_key = ALIASES.get(query_clean)
        resolved_key = alias_key if alias_key else query_clean
        
        # 2. apps.json Config Lookup
        config_entry = self.apps_config.get(resolved_key)
        if config_entry:
            exe_name = config_entry.get("exe", "")
            # Check PATH first
            path_resolved = shutil.which(exe_name)
            if path_resolved:
                return path_resolved, 1.0, "apps_json_path"
            # Check registry app paths
            reg_resolved = self.get_registry_path(resolved_key)
            if reg_resolved:
                return reg_resolved, 1.0, "registry_app_paths"
            # Check dynamic Start Menu shortcut
            with self._cache_lock:
                shortcut = self.start_menu_cache.get(resolved_key)
                if shortcut:
                    return shortcut, 1.0, "start_menu_shortcut"

        # 3. Registry Direct Lookup for key
        reg_path = self.get_registry_path(resolved_key)
        if reg_path:
            return reg_path, 1.0, "registry_direct"

        # 4. UWP Protocol verification
        uwp_uri = UWP_PROTOCOLS.get(resolved_key)
        if uwp_uri:
            return uwp_uri, 1.0, "uwp_protocol"

        # 5. Start Menu exact cache match
        with self._cache_lock:
            shortcut = self.start_menu_cache.get(resolved_key)
            if shortcut:
                return shortcut, 1.0, "start_menu_exact"

        # 6. System PATH Executable Resolution
        path_exe = shutil.which(resolved_key)
        if path_exe:
            return path_exe, 1.0, "system_path"

        # 7. Fuzzy matching
        search_space: List[str] = list(ALIASES.keys()) + list(self.apps_config.keys())
        with self._cache_lock:
            search_space.extend(self.start_menu_cache.keys())
        search_space = list(set(search_space))

        if HAS_RAPIDFUZZ and fuzz is not None:
            best_match = process.extractOne(resolved_key, search_space, scorer=fuzz.ratio)
            if best_match and best_match[1] >= 82.0:
                matched_key = best_match[0]
                conf = float(best_match[1]) / 100.0
                return self._resolve_matched_key(matched_key, conf, f"fuzzy_rapidfuzz ({matched_key})")
        else:
            close_matches = difflib.get_close_matches(resolved_key, search_space, n=1, cutoff=0.8)
            if close_matches:
                matched_key = close_matches[0]
                return self._resolve_matched_key(matched_key, 0.85, f"fuzzy_difflib ({matched_key})")

        # Return the original key as fallback with low confidence
        return query, 0.2, "fallback"

    def _resolve_matched_key(self, matched_key: str, confidence: float, method: str) -> Tuple[Optional[str], float, str]:
        """Helper to resolve a key matched via fuzzy logic."""
        # 1. Alias lookup
        canon_key = ALIASES.get(matched_key, matched_key)
        
        # 2. config lookup
        config_entry = self.apps_config.get(canon_key)
        if config_entry:
            exe_name = config_entry.get("exe", "")
            path_resolved = shutil.which(exe_name)
            if path_resolved:
                return path_resolved, confidence, method
                
        # 3. registry lookup
        reg_resolved = self.get_registry_path(canon_key)
        if reg_resolved:
            return reg_resolved, confidence, method

        # 4. UWP protocol lookup
        uwp_uri = UWP_PROTOCOLS.get(canon_key)
        if uwp_uri:
            return uwp_uri, confidence, method

        # 5. Start Menu lookup
        with self._cache_lock:
            shortcut = self.start_menu_cache.get(matched_key)
            if shortcut:
                return shortcut, confidence, method

        return matched_key, confidence, method


_resolver: Optional[AppResolver] = None

def get_app_resolver() -> AppResolver:
    """Return the global AppResolver singleton."""
    global _resolver
    if _resolver is None:
        _resolver = AppResolver()
    return _resolver
