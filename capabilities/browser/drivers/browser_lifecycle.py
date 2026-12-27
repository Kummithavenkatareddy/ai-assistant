"""
Intelligent Runtime Browser Selection & Lifecycle Manager (Phase 15 WP2).
capabilities/browser/drivers/browser_lifecycle.py

Implements runtime-based browser selection with Chrome 136+ remote-debugging compliance:
1. Inspect available browser instances and existing SAM-managed sessions.
2. Determine actual connectivity, ownership, and compatibility (loopback-only, valid CDP /json/version).
3. Reuse a suitable authorized browser session when possible.
4. Otherwise resolve an eligible SAM-managed persistent or temporary isolated profile
   (prompting via PendingInteraction + React frontend when multiple eligible profiles
   exist without a stored preference).
5. Launch a separate controllable Chrome instance bound to 127.0.0.1:<free_port> with a
   dedicated non-default --user-data-dir (compliant with Chrome 136+ restrictions).
6. Establish Playwright CDP readiness within bounded timeouts; never terminate unrelated
   user-owned Chrome processes and never copy personal Chrome databases/cookies/passwords.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from logs.logger import logger


class BrowserProfileKind(str, Enum):
    SAM_MANAGED_PERSISTENT = "SAM_MANAGED_PERSISTENT"
    TEMPORARY_ISOLATED = "TEMPORARY_ISOLATED"
    AUTHORIZED_CDP_EXISTING = "AUTHORIZED_CDP_EXISTING"


class BrowserAttachmentPolicy(str, Enum):
    REUSE_OR_LAUNCH_MANAGED = "REUSE_OR_LAUNCH_MANAGED"
    ATTACH_EXISTING_ONLY = "ATTACH_EXISTING_ONLY"
    LAUNCH_TEMPORARY_ISOLATED = "LAUNCH_TEMPORARY_ISOLATED"


@dataclass
class SAMBrowserProfile:
    """Metadata for a SAM-managed browser profile (never copies personal Chrome DBs)."""

    profile_id: str
    display_name: str
    user_data_dir: str
    kind: BrowserProfileKind = BrowserProfileKind.SAM_MANAGED_PERSISTENT
    is_default: bool = False
    last_used_at: float = 0.0
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "display_name": self.display_name,
            "user_data_dir": self.user_data_dir,
            "kind": self.kind.value,
            "is_default": self.is_default,
            "last_used_at": self.last_used_at,
            "notes": self.notes,
        }


@dataclass
class BrowserInstanceProbe:
    """Diagnostic result of inspecting a candidate CDP browser endpoint."""

    endpoint: str
    reachable: bool = False
    authorized: bool = False
    compatible: bool = False
    sam_managed: bool = False
    browser_name: str = ""
    browser_major_version: int = 0
    ws_debugger_url: str = ""
    target_count: int = 0
    rejection_reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class BrowserEnvironmentReport:
    """Snapshot of local browser runtime capabilities and existing instances."""

    chrome_exe: Optional[str] = None
    chrome_version: str = ""
    chrome_major_version: int = 0
    chrome_136_plus_restrictions: bool = False
    playwright_version: str = ""
    user_chrome_running: bool = False
    sam_managed_sessions: List[Dict[str, Any]] = field(default_factory=list)
    candidate_probes: List[BrowserInstanceProbe] = field(default_factory=list)
    eligible_profiles: List[SAMBrowserProfile] = field(default_factory=list)
    preferred_profile_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "chrome_exe": self.chrome_exe,
            "chrome_version": self.chrome_version,
            "chrome_major_version": self.chrome_major_version,
            "chrome_136_plus_restrictions": self.chrome_136_plus_restrictions,
            "playwright_version": self.playwright_version,
            "user_chrome_running": self.user_chrome_running,
            "sam_managed_sessions": list(self.sam_managed_sessions),
            "candidate_probes": [p.to_dict() for p in self.candidate_probes],
            "eligible_profiles": [p.to_dict() for p in self.eligible_profiles],
            "preferred_profile_id": self.preferred_profile_id,
        }


@dataclass
class ManagedBrowserInstance:
    """Tracks one SAM-attached or SAM-launched browser runtime."""

    instance_id: str
    cdp_endpoint: str
    profile_id: str
    profile_kind: BrowserProfileKind
    user_data_dir: str
    pid: Optional[int] = None
    sam_owned_process: bool = False
    browser_version: str = ""
    created_at: float = field(default_factory=time.time)
    last_verified_at: float = field(default_factory=time.time)
    temp_dir_to_cleanup: Optional[str] = None
    connected: bool = False
    status: str = "READY"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "instance_id": self.instance_id,
            "cdp_endpoint": self.cdp_endpoint,
            "profile_id": self.profile_id,
            "profile_kind": self.profile_kind.value,
            "user_data_dir": self.user_data_dir,
            "pid": self.pid,
            "sam_owned_process": self.sam_owned_process,
            "browser_version": self.browser_version,
            "created_at": self.created_at,
            "last_verified_at": self.last_verified_at,
            "connected": self.connected,
            "status": self.status,
        }


@dataclass
class BrowserSelectionOutcome:
    """Outcome of runtime browser selection & readiness establishment."""

    success: bool
    mode: str = ""  # REUSED_SESSION | ATTACHED_EXISTING | LAUNCHED_MANAGED | LAUNCHED_TEMPORARY | PROFILE_SELECTION_REQUIRED | FAILED
    instance: Optional[ManagedBrowserInstance] = None
    requires_profile_selection: bool = False
    candidate_profiles: List[Dict[str, Any]] = field(default_factory=list)
    pending_interaction_id: Optional[str] = None
    rejected_attachments: List[Dict[str, Any]] = field(default_factory=list)
    error: str = ""
    error_code: str = ""
    latency_ms: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "success": self.success,
            "mode": self.mode,
            "instance": self.instance.to_dict() if self.instance else None,
            "requires_profile_selection": self.requires_profile_selection,
            "candidate_profiles": list(self.candidate_profiles),
            "pending_interaction_id": self.pending_interaction_id,
            "rejected_attachments": list(self.rejected_attachments),
            "error": self.error,
            "error_code": self.error_code,
            "latency_ms": round(self.latency_ms, 2),
        }


def _resolve_sam_browser_root() -> Path:
    """Returns isolated SAM browser state root (respects SAM_DATA_DIR)."""
    data_dir = os.environ.get("SAM_DATA_DIR", "").strip()
    if data_dir:
        return Path(data_dir) / "browser_profiles"
    return Path.home() / ".sam" / "browser_profiles"


def _default_chrome_user_data_dir() -> Path:
    local_app_data = os.getenv("LOCALAPPDATA", "")
    if local_app_data:
        return Path(local_app_data) / "Google" / "Chrome" / "User Data"
    return Path.home() / ".config" / "google-chrome"


def _is_loopback_endpoint(endpoint: str) -> bool:
    """Security boundary: debugging endpoints must be strictly loopback unless explicitly verified."""
    try:
        parsed = urllib.parse.urlparse(endpoint.strip())
        if parsed.scheme not in ("http", "https", "ws", "wss"):
            return False
        host = (parsed.hostname or "").lower()
        return host in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


def _allocate_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _get_pe_version_windows(exe_path: str) -> str:
    if sys.platform != "win32" or not exe_path or not os.path.isfile(exe_path):
        return ""
    try:
        import ctypes

        size = ctypes.windll.version.GetFileVersionInfoSizeW(exe_path, None)
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not ctypes.windll.version.GetFileVersionInfoW(exe_path, None, size, buf):
            return ""
        val_ptr = ctypes.c_void_p()
        val_len = ctypes.c_uint()
        if ctypes.windll.version.VerQueryValueW(buf, "\\", ctypes.byref(val_ptr), ctypes.byref(val_len)):
            class _VS_FIXEDFILEINFO(ctypes.Structure):
                _fields_ = [
                    ("dwSignature", ctypes.c_uint32),
                    ("dwStrucVersion", ctypes.c_uint32),
                    ("dwFileVersionMS", ctypes.c_uint32),
                    ("dwFileVersionLS", ctypes.c_uint32),
                    ("dwProductVersionMS", ctypes.c_uint32),
                    ("dwProductVersionLS", ctypes.c_uint32),
                    ("dwFileFlagsMask", ctypes.c_uint32),
                    ("dwFileFlags", ctypes.c_uint32),
                    ("dwFileOS", ctypes.c_uint32),
                    ("dwFileType", ctypes.c_uint32),
                    ("dwFileSubtype", ctypes.c_uint32),
                    ("dwFileDateMS", ctypes.c_uint32),
                    ("dwFileDateLS", ctypes.c_uint32),
                ]

            info = ctypes.cast(val_ptr, ctypes.POINTER(_VS_FIXEDFILEINFO)).contents
            ms = info.dwProductVersionMS
            ls = info.dwProductVersionLS
            return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    except Exception:
        return ""
    return ""


def _parse_major_version(ver_str: str) -> int:
    if not ver_str:
        return 0
    for token in str(ver_str).replace("/", " ").replace("-", " ").split():
        head = token.split(".")[0]
        if head.isdigit():
            return int(head)
    return 0


class SAMBrowserProfileStore:
    """Manages persistent SAM-managed browser profiles and remembered preferences."""

    def __init__(self, root_dir: Optional[Path] = None) -> None:
        self._root_override = Path(root_dir) if root_dir else None
        self._lock = threading.RLock()

    @property
    def root_dir(self) -> Path:
        return self._root_override or _resolve_sam_browser_root()

    @property
    def registry_file(self) -> Path:
        return self.root_dir / "sam_profiles.json"

    def _load_state(self) -> Dict[str, Any]:
        if not self.registry_file.is_file():
            return {"preferred_profile_id": None, "profiles": {}}
        try:
            data = json.loads(self.registry_file.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("preferred_profile_id", None)
                data.setdefault("profiles", {})
                return data
        except Exception as exc:
            logger.warning(f"[SAMBrowserProfileStore] Failed loading registry: {exc}")
        return {"preferred_profile_id": None, "profiles": {}}

    def _save_state(self, state: Dict[str, Any]) -> None:
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.registry_file.write_text(json.dumps(state, indent=2), encoding="utf-8")

    def ensure_profile(
        self,
        profile_id: str = "sam_default",
        display_name: Optional[str] = None,
        *,
        set_as_preferred: bool = False,
        notes: str = "",
    ) -> SAMBrowserProfile:
        """Creates or loads an isolated SAM-managed persistent profile directory."""
        clean_id = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in (profile_id or "sam_default")).strip("_")
        if not clean_id:
            clean_id = "sam_default"
        with self._lock:
            state = self._load_state()
            prof_dir = self.root_dir / clean_id
            prof_dir.mkdir(parents=True, exist_ok=True)
            existing = state["profiles"].get(clean_id, {})
            prof = SAMBrowserProfile(
                profile_id=clean_id,
                display_name=display_name or existing.get("display_name") or clean_id.replace("_", " ").title(),
                user_data_dir=str(prof_dir),
                kind=BrowserProfileKind.SAM_MANAGED_PERSISTENT,
                is_default=bool(existing.get("is_default", clean_id == "sam_default")),
                last_used_at=float(existing.get("last_used_at", 0.0)),
                notes=notes or existing.get("notes", ""),
            )
            state["profiles"][clean_id] = prof.to_dict()
            if set_as_preferred:
                state["preferred_profile_id"] = clean_id
            self._save_state(state)
            return prof

    def list_profiles(self, ensure_default: bool = True) -> List[SAMBrowserProfile]:
        with self._lock:
            state = self._load_state()
            raw_profiles = state.get("profiles") or {}
            if not raw_profiles and ensure_default:
                default_prof = self.ensure_profile("sam_default", "SAM Default")
                return [default_prof]
            out: List[SAMBrowserProfile] = []
            for pid, info in raw_profiles.items():
                pdir = str(info.get("user_data_dir") or (self.root_dir / pid))
                out.append(
                    SAMBrowserProfile(
                        profile_id=pid,
                        display_name=str(info.get("display_name") or pid),
                        user_data_dir=pdir,
                        kind=BrowserProfileKind(info.get("kind", BrowserProfileKind.SAM_MANAGED_PERSISTENT.value)),
                        is_default=bool(info.get("is_default", False)),
                        last_used_at=float(info.get("last_used_at", 0.0)),
                        notes=str(info.get("notes", "")),
                    )
                )
            return out

    def get_preferred_profile_id(self) -> Optional[str]:
        with self._lock:
            state = self._load_state()
            pref = state.get("preferred_profile_id")
            return str(pref) if pref else None

    def set_preferred_profile(self, profile_id: Optional[str]) -> bool:
        with self._lock:
            state = self._load_state()
            if profile_id is not None and profile_id not in (state.get("profiles") or {}):
                return False
            state["preferred_profile_id"] = profile_id
            self._save_state(state)
            return True

    def get_visibility_preference(self) -> str:
        """Returns persisted browser execution visibility preference ('visible' or 'background')."""
        with self._lock:
            state = self._load_state()
            vis = str(state.get("browser_visibility") or "visible").strip().lower()
            return vis if vis in ("visible", "background") else "visible"

    def set_visibility_preference(self, visibility: str) -> str:
        """Persists browser execution visibility preference ('visible' or 'background')."""
        norm = "background" if str(visibility or "").strip().lower() in ("background", "headless", "hidden") else "visible"
        with self._lock:
            state = self._load_state()
            state["browser_visibility"] = norm
            self._save_state(state)
            return norm

    def get_visualization_preferences(self) -> Dict[str, bool]:
        """Returns persisted Execution Visualization preferences (WP6)."""
        defaults = {
            "show_virtual_cursor": True,
            "highlight_active_elements": True,
            "show_action_descriptions": True,
            "performance_mode": False,
        }
        with self._lock:
            state = self._load_state()
            raw = state.get("execution_visualization")
            if not isinstance(raw, dict):
                return dict(defaults)
            return {
                "show_virtual_cursor": bool(raw.get("show_virtual_cursor", True)),
                "highlight_active_elements": bool(raw.get("highlight_active_elements", True)),
                "show_action_descriptions": bool(raw.get("show_action_descriptions", True)),
                "performance_mode": bool(raw.get("performance_mode", False)),
            }

    def set_visualization_preferences(self, updates: Optional[Dict[str, Any]]) -> Dict[str, bool]:
        """Persists Execution Visualization preferences & updates the active controller immediately."""
        current = self.get_visualization_preferences()
        if isinstance(updates, dict):
            for k in ("show_virtual_cursor", "highlight_active_elements", "show_action_descriptions", "performance_mode"):
                if k in updates and updates[k] is not None:
                    current[k] = bool(updates[k])
        with self._lock:
            state = self._load_state()
            state["execution_visualization"] = dict(current)
            self._save_state(state)
        try:
            from contracts.visualization import VisualizationPreferences
            from execution.visualization.controller import get_visualization_controller

            get_visualization_controller().set_preferences(VisualizationPreferences.from_dict(current))
        except Exception:
            pass
        return dict(current)

    def mark_used(self, profile_id: str) -> None:
        with self._lock:
            state = self._load_state()
            if profile_id in (state.get("profiles") or {}):
                state["profiles"][profile_id]["last_used_at"] = time.time()
                self._save_state(state)

    def match_profile(self, query: str) -> Optional[SAMBrowserProfile]:
        q = str(query or "").strip().lower()
        if not q:
            return None
        profiles = self.list_profiles(ensure_default=False)
        for p in profiles:
            if p.profile_id.lower() == q or p.display_name.lower() == q:
                return p
        matches = [p for p in profiles if q in p.profile_id.lower() or q in p.display_name.lower()]
        if len(matches) == 1:
            return matches[0]
        return None


class BrowserLifecycleManager:
    """
    Runtime-adaptive browser selection, profile resolution, launch, attachment,
    disconnect detection, and reconnect manager.
    """

    _instance: Optional["BrowserLifecycleManager"] = None
    _singleton_lock = threading.Lock()

    def __init__(
        self,
        profile_store: Optional[SAMBrowserProfileStore] = None,
        launch_timeout_s: float = 10.0,
        connect_timeout_s: float = 4.0,
    ) -> None:
        self.profile_store = profile_store or SAMBrowserProfileStore()
        self.launch_timeout_s = float(launch_timeout_s)
        self.connect_timeout_s = float(connect_timeout_s)
        self._lock = threading.RLock()
        self._instances: Dict[str, ManagedBrowserInstance] = {}
        self._managed_pids: set[int] = set()

    @classmethod
    def get_instance(cls) -> "BrowserLifecycleManager":
        with cls._singleton_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        with cls._singleton_lock:
            if cls._instance is not None:
                cls._instance.shutdown_all_managed()
            cls._instance = None

    def is_sam_managed_pid(self, pid: int) -> bool:
        with self._lock:
            return pid in self._managed_pids

    def list_managed_instances(self) -> List[ManagedBrowserInstance]:
        with self._lock:
            return list(self._instances.values())

    def get_instance_by_id(self, instance_id: str) -> Optional[ManagedBrowserInstance]:
        with self._lock:
            return self._instances.get(instance_id)

    def probe_cdp_endpoint(
        self,
        endpoint: str,
        *,
        timeout_s: float = 1.2,
        require_chrome: bool = True,
    ) -> BrowserInstanceProbe:
        """
        Inspects a candidate CDP endpoint for security (loopback-only), reachability,
        protocol compatibility, and live page/target availability.
        """
        ep = (endpoint or "").strip().rstrip("/")
        probe = BrowserInstanceProbe(endpoint=ep)
        if not _is_loopback_endpoint(ep):
            probe.rejection_reason = "UNAUTHORIZED_NON_LOOPBACK_ENDPOINT"
            return probe
        probe.authorized = True

        with self._lock:
            probe.sam_managed = any(inst.cdp_endpoint.rstrip("/") == ep for inst in self._instances.values())

        mock_or_fast_targets = None
        try:
            from capabilities.browser.drivers.chrome_cdp_manager import _probe_cdp
            mock_or_fast_targets = _probe_cdp(ep)
        except Exception:
            mock_or_fast_targets = None

        try:
            ver_req = urllib.request.Request(f"{ep}/json/version", headers={"User-Agent": "SAM-BrowserLifecycle/1.0"})
            with urllib.request.urlopen(ver_req, timeout=timeout_s) as resp:
                if resp.status != 200:
                    probe.rejection_reason = f"CDP_VERSION_HTTP_{resp.status}"
                    return probe
                ver_data = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            if isinstance(mock_or_fast_targets, list) and len(mock_or_fast_targets) > 0:
                probe.reachable = True
                probe.target_count = len(mock_or_fast_targets)
                probe.browser_name = "Chrome (CDP)"
                probe.compatible = True
                return probe
            probe.rejection_reason = f"CDP_UNREACHABLE: {exc}"
            return probe

        probe.reachable = True
        browser_str = str(ver_data.get("Browser") or "")
        ws_url = str(ver_data.get("webSocketDebuggerUrl") or "")
        probe.browser_name = browser_str
        probe.browser_major_version = _parse_major_version(browser_str)
        probe.ws_debugger_url = ws_url

        if not ws_url:
            probe.rejection_reason = "INCOMPATIBLE_MISSING_WS_DEBUGGER_URL"
            return probe

        if require_chrome and browser_str and not any(b in browser_str.lower() for b in ("chrome", "chromium", "edg", "headless")):
            probe.rejection_reason = f"INCOMPATIBLE_BROWSER_ENGINE:{browser_str}"
            return probe

        try:
            tgt_req = urllib.request.Request(f"{ep}/json", headers={"User-Agent": "SAM-BrowserLifecycle/1.0"})
            with urllib.request.urlopen(tgt_req, timeout=timeout_s) as resp:
                if resp.status == 200:
                    targets = json.loads(resp.read().decode("utf-8"))
                    if isinstance(targets, list):
                        probe.target_count = len(targets)
                    else:
                        probe.rejection_reason = "INCOMPATIBLE_JSON_TARGETS_FORMAT"
                        return probe
        except Exception as exc:
            probe.rejection_reason = f"CDP_TARGETS_FAILED: {exc}"
            return probe

        probe.compatible = True
        return probe

    def inspect_environment(
        self,
        candidate_endpoints: Optional[List[str]] = None,
    ) -> BrowserEnvironmentReport:
        """
        Inspects installed Chrome/Playwright versions, running Chrome processes,
        managed sessions, candidate CDP endpoints, and eligible SAM profiles.
        """
        from capabilities.browser.drivers.chrome_cdp_manager import (
            CDP_ENDPOINT,
            _find_chrome_exe,
            _is_chrome_running,
        )

        chrome_exe = _find_chrome_exe()
        chrome_ver = _get_pe_version_windows(chrome_exe or "")
        major = _parse_major_version(chrome_ver)

        pw_ver = ""
        try:
            from importlib.metadata import version

            pw_ver = version("playwright")
        except Exception:
            pw_ver = ""

        endpoints: List[str] = []
        with self._lock:
            for inst in self._instances.values():
                if inst.cdp_endpoint and inst.cdp_endpoint not in endpoints:
                    endpoints.append(inst.cdp_endpoint)
        for ep in (candidate_endpoints or [CDP_ENDPOINT]):
            if ep and ep not in endpoints:
                endpoints.append(ep)

        probes = [self.probe_cdp_endpoint(ep) for ep in endpoints]
        profiles = self.profile_store.list_profiles(ensure_default=True)
        pref_id = self.profile_store.get_preferred_profile_id()

        with self._lock:
            managed_list = [inst.to_dict() for inst in self._instances.values()]

        return BrowserEnvironmentReport(
            chrome_exe=chrome_exe,
            chrome_version=chrome_ver,
            chrome_major_version=major,
            chrome_136_plus_restrictions=(major >= 136 or major == 0),
            playwright_version=pw_ver,
            user_chrome_running=bool(_is_chrome_running()),
            sam_managed_sessions=managed_list,
            candidate_probes=probes,
            eligible_profiles=profiles,
            preferred_profile_id=pref_id,
        )

    def resolve_profile(
        self,
        *,
        requested_profile: Optional[str] = None,
        temporary_isolated: bool = False,
        session_id: str = "default_session",
        task_id: Optional[str] = None,
        remember_preference: bool = False,
        require_account_profile: bool = False,
    ) -> Tuple[Optional[SAMBrowserProfile], Optional[BrowserSelectionOutcome]]:
        """
        Resolves the profile to use, or returns a PROFILE_SELECTION_REQUIRED outcome
        backed by PendingInteraction when multiple eligible profiles exist and no
        preference or explicit selection is stored.
        """
        if temporary_isolated:
            tmp_dir = tempfile.mkdtemp(prefix="sam_browser_tmp_")
            prof = SAMBrowserProfile(
                profile_id=f"tmp_{uuid.uuid4().hex[:8]}",
                display_name="Temporary Isolated Session",
                user_data_dir=tmp_dir,
                kind=BrowserProfileKind.TEMPORARY_ISOLATED,
            )
            return prof, None

        if requested_profile:
            matched = self.profile_store.match_profile(requested_profile)
            if matched is None:
                matched = self.profile_store.ensure_profile(
                    requested_profile,
                    display_name=requested_profile.replace("_", " ").title(),
                    set_as_preferred=remember_preference,
                )
            elif remember_preference:
                self.profile_store.set_preferred_profile(matched.profile_id)
            return matched, None

        profiles = self.profile_store.list_profiles(ensure_default=True)
        pref_id = self.profile_store.get_preferred_profile_id()
        if pref_id:
            for p in profiles:
                if p.profile_id == pref_id:
                    return p, None

        if len(profiles) == 1:
            return profiles[0], None

        # For public read-only browsing (e.g. 'Open Wikipedia in Chrome'), select the default
        # SAM-managed profile automatically without interrupting for account choice.
        if not require_account_profile:
            for p in profiles:
                if p.is_default or p.profile_id == "sam_default":
                    return p, None

        # Multiple eligible profiles exist and no preference/request was given for an account-specific task.
        # Prompt user via PendingInteraction + EventBus (React frontend) rather than guessing.
        candidates_info = [p.to_dict() for p in profiles]
        candidate_names = [p.display_name for p in profiles]
        pi_id = ""
        try:
            from interaction.pending.pending_interaction import (
                PendingInteraction,
                get_pending_interaction_manager,
            )
            from events.state import emit_event

            pi = PendingInteraction(
                goal_id=task_id or f"browser_prof_{uuid.uuid4().hex[:8]}",
                task_id=task_id,
                session_id=session_id,
                workflow_type="BROWSER_PROFILE_SELECTION",
                question_type="PROFILE_SELECTION",
                question="Multiple browser profiles are configured. Which profile should SAM use?",
                candidates=candidate_names,
                known_entities={"profiles": candidates_info},
                missing_slots=["browser_profile"],
                waiting_for="browser_profile",
            )
            get_pending_interaction_manager().register(pi)
            pi_id = pi.interaction_id
            emit_event(
                "BROWSER_PROFILE_SELECTION_REQUIRED",
                {
                    "session_id": session_id,
                    "task_id": task_id,
                    "interaction_id": pi_id,
                    "profiles": candidates_info,
                    "candidates": candidate_names,
                },
            )
        except Exception as exc:
            logger.debug(f"[BrowserLifecycle] PendingInteraction registration warning: {exc}")

        return None, BrowserSelectionOutcome(
            success=False,
            mode="PROFILE_SELECTION_REQUIRED",
            requires_profile_selection=True,
            candidate_profiles=candidates_info,
            pending_interaction_id=pi_id or None,
            error="Multiple eligible browser profiles exist; user selection required.",
            error_code="PROFILE_SELECTION_REQUIRED",
        )

    def ensure_browser_ready(
        self,
        *,
        requested_profile: Optional[str] = None,
        preferred_endpoint: Optional[str] = None,
        policy: BrowserAttachmentPolicy = BrowserAttachmentPolicy.REUSE_OR_LAUNCH_MANAGED,
        temporary_isolated: bool = False,
        headless: Optional[bool] = None,
        session_id: str = "default_session",
        task_id: Optional[str] = None,
        remember_preference: bool = False,
        require_account_profile: bool = False,
        launch_fn: Optional[Callable[[str, int, str, bool], Optional[int]]] = None,
    ) -> BrowserSelectionOutcome:
        """
        Authoritative WP2 runtime selection sequence:
        1. Inspect available SAM-managed sessions and candidate CDP endpoints.
        2. Verify actual connectivity, ownership, and compatibility.
        3. Reuse an authorized compatible session when policy permits.
        4. Otherwise resolve profile (persistent SAM or temporary isolated).
        5. Launch a separate controllable Chrome instance with isolated non-default
           --user-data-dir on 127.0.0.1:<free_port> and verify readiness within bounded timeout.
        """
        t0 = time.perf_counter()
        rejected: List[Dict[str, Any]] = []
        if headless is None:
            headless = self.profile_store.get_visibility_preference() == "background"

        # Resolve target profile first if temporary or explicitly requested so we don't reuse a mismatched profile
        profile: Optional[SAMBrowserProfile] = None
        if policy != BrowserAttachmentPolicy.ATTACH_EXISTING_ONLY:
            profile, sel_outcome = self.resolve_profile(
                requested_profile=requested_profile,
                temporary_isolated=(temporary_isolated or policy == BrowserAttachmentPolicy.LAUNCH_TEMPORARY_ISOLATED),
                session_id=session_id,
                task_id=task_id,
                remember_preference=remember_preference,
                require_account_profile=require_account_profile,
            )
            if sel_outcome is not None:
                sel_outcome.latency_ms = (time.perf_counter() - t0) * 1000.0
                return sel_outcome

        # Step 1-3: Check existing SAM-managed instances or authorized CDP endpoint (unless temporary isolated)
        if policy != BrowserAttachmentPolicy.LAUNCH_TEMPORARY_ISOLATED and not temporary_isolated:
            if policy != BrowserAttachmentPolicy.ATTACH_EXISTING_ONLY:
                with self._lock:
                    existing_list = list(self._instances.values())
                for inst in existing_list:
                    if profile is not None and inst.profile_id != profile.profile_id:
                        continue
                    probe = self.probe_cdp_endpoint(inst.cdp_endpoint, timeout_s=min(1.5, self.connect_timeout_s))
                    if probe.reachable and probe.authorized and probe.compatible:
                        inst.connected = True
                        inst.last_verified_at = time.time()
                        inst.status = "READY"
                        return BrowserSelectionOutcome(
                            success=True,
                            mode="REUSED_SESSION",
                            instance=inst,
                            rejected_attachments=rejected,
                            latency_ms=(time.perf_counter() - t0) * 1000.0,
                        )
                    rejected.append(probe.to_dict())

            # Check explicit or default CDP endpoint if provided/available
            if preferred_endpoint:
                probe = self.probe_cdp_endpoint(preferred_endpoint, timeout_s=min(1.5, self.connect_timeout_s))
                if probe.reachable and probe.authorized and probe.compatible:
                    inst = ManagedBrowserInstance(
                        instance_id=f"brinst_{uuid.uuid4().hex[:8]}",
                        cdp_endpoint=probe.endpoint,
                        profile_id=profile.profile_id if profile else "external_cdp",
                        profile_kind=BrowserProfileKind.AUTHORIZED_CDP_EXISTING,
                        user_data_dir="",
                        sam_owned_process=False,
                        browser_version=probe.browser_name,
                        connected=True,
                        status="READY",
                    )
                    with self._lock:
                        self._instances[inst.instance_id] = inst
                    return BrowserSelectionOutcome(
                        success=True,
                        mode="ATTACHED_EXISTING",
                        instance=inst,
                        rejected_attachments=rejected,
                        latency_ms=(time.perf_counter() - t0) * 1000.0,
                    )
                rejected.append(probe.to_dict())
                if policy == BrowserAttachmentPolicy.ATTACH_EXISTING_ONLY:
                    return BrowserSelectionOutcome(
                        success=False,
                        mode="FAILED",
                        rejected_attachments=rejected,
                        error=f"Incompatible or unauthorized CDP endpoint '{preferred_endpoint}': {probe.rejection_reason}",
                        error_code=probe.rejection_reason or "INCOMPATIBLE_CDP_ATTACHMENT",
                        latency_ms=(time.perf_counter() - t0) * 1000.0,
                    )

        if policy == BrowserAttachmentPolicy.ATTACH_EXISTING_ONLY:
            return BrowserSelectionOutcome(
                success=False,
                mode="FAILED",
                rejected_attachments=rejected,
                error="No compatible existing CDP browser session available.",
                error_code="NO_COMPATIBLE_CDP_SESSION",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # Step 4-5: Launch separate controllable Chrome instance with non-default user-data-dir
        assert profile is not None
        if os.path.normcase(os.path.abspath(profile.user_data_dir)) == os.path.normcase(
            os.path.abspath(str(_default_chrome_user_data_dir()))
        ):
            return BrowserSelectionOutcome(
                success=False,
                mode="FAILED",
                rejected_attachments=rejected,
                error="Refusing to attach remote debugging to default personal Chrome User Data directory (Chrome 136+ policy).",
                error_code="DEFAULT_USER_DATA_DIR_FORBIDDEN",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        from capabilities.browser.drivers.chrome_cdp_manager import _find_chrome_exe

        chrome_exe = _find_chrome_exe()
        if not chrome_exe and launch_fn is None:
            return BrowserSelectionOutcome(
                success=False,
                mode="FAILED",
                rejected_attachments=rejected,
                error="Google Chrome executable not found.",
                error_code="CHROME_EXECUTABLE_NOT_FOUND",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        port = _allocate_loopback_port()
        endpoint = f"http://127.0.0.1:{port}"
        pid = (
            launch_fn(chrome_exe or "chrome.exe", port, profile.user_data_dir, headless)
            if launch_fn is not None
            else self._spawn_managed_chrome(chrome_exe or "", port, profile.user_data_dir, headless=headless)
        )
        if pid is None:
            return BrowserSelectionOutcome(
                success=False,
                mode="FAILED",
                rejected_attachments=rejected,
                error="Failed to spawn controllable Chrome instance.",
                error_code="CHROME_LAUNCH_FAILED",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        # Step 6: Bounded readiness polling
        deadline = time.monotonic() + self.launch_timeout_s
        ready_probe: Optional[BrowserInstanceProbe] = None
        while time.monotonic() < deadline:
            probe = self.probe_cdp_endpoint(endpoint, timeout_s=1.0)
            if probe.reachable and probe.authorized and probe.compatible:
                ready_probe = probe
                break
            time.sleep(0.2)

        if ready_probe is None:
            self._terminate_managed_pid(pid)
            return BrowserSelectionOutcome(
                success=False,
                mode="FAILED",
                rejected_attachments=rejected,
                error=f"SAM-managed Chrome launched (pid={pid}) but CDP did not become ready within {self.launch_timeout_s:.1f}s.",
                error_code="CDP_LAUNCH_TIMEOUT",
                latency_ms=(time.perf_counter() - t0) * 1000.0,
            )

        if profile.kind == BrowserProfileKind.SAM_MANAGED_PERSISTENT:
            self.profile_store.mark_used(profile.profile_id)

        inst = ManagedBrowserInstance(
            instance_id=f"brinst_{uuid.uuid4().hex[:8]}",
            cdp_endpoint=endpoint,
            profile_id=profile.profile_id,
            profile_kind=profile.kind,
            user_data_dir=profile.user_data_dir,
            pid=pid,
            sam_owned_process=True,
            browser_version=ready_probe.browser_name,
            temp_dir_to_cleanup=(profile.user_data_dir if profile.kind == BrowserProfileKind.TEMPORARY_ISOLATED else None),
            connected=True,
            status="READY",
        )
        with self._lock:
            self._instances[inst.instance_id] = inst
            if pid > 0:
                self._managed_pids.add(pid)

        mode_name = (
            "LAUNCHED_TEMPORARY"
            if profile.kind == BrowserProfileKind.TEMPORARY_ISOLATED
            else "LAUNCHED_MANAGED"
        )
        logger.info(
            f"[BROWSER_LIFECYCLE] mode={mode_name} instance_id={inst.instance_id} "
            f"profile={profile.profile_id} endpoint={endpoint} pid={pid}"
        )
        return BrowserSelectionOutcome(
            success=True,
            mode=mode_name,
            instance=inst,
            rejected_attachments=rejected,
            latency_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def reconnect_instance(
        self,
        instance_id: Optional[str] = None,
        *,
        profile_id: Optional[str] = None,
        headless: bool = False,
    ) -> BrowserSelectionOutcome:
        """
        Checks connectivity of an existing instance; if disconnected, safely relaunches
        the same persistent SAM profile (never killing unrelated user Chrome).
        """
        inst = self.get_instance_by_id(instance_id) if instance_id else None
        if inst is not None:
            probe = self.probe_cdp_endpoint(inst.cdp_endpoint, timeout_s=1.2)
            if probe.reachable and probe.authorized and probe.compatible:
                inst.connected = True
                inst.last_verified_at = time.time()
                inst.status = "READY"
                return BrowserSelectionOutcome(success=True, mode="RECONNECTED_EXISTING", instance=inst)
            # Mark old disconnected instance dead and relaunch persistent profile
            inst.connected = False
            inst.status = "DISCONNECTED"
            target_profile = profile_id or (
                inst.profile_id if inst.profile_kind == BrowserProfileKind.SAM_MANAGED_PERSISTENT else None
            )
            with self._lock:
                self._instances.pop(inst.instance_id, None)
            return self.ensure_browser_ready(
                requested_profile=target_profile,
                policy=BrowserAttachmentPolicy.REUSE_OR_LAUNCH_MANAGED,
                headless=headless,
            )

        return self.ensure_browser_ready(
            requested_profile=profile_id,
            policy=BrowserAttachmentPolicy.REUSE_OR_LAUNCH_MANAGED,
            headless=headless,
        )

    def close_instance(self, instance_id: str) -> bool:
        """Closes ONLY a SAM-owned browser instance; never terminates user-owned Chrome."""
        with self._lock:
            inst = self._instances.pop(instance_id, None)
        if inst is None:
            return False
        if inst.sam_owned_process and inst.pid:
            self._terminate_managed_pid(inst.pid)
        if inst.temp_dir_to_cleanup and os.path.isdir(inst.temp_dir_to_cleanup):
            shutil.rmtree(inst.temp_dir_to_cleanup, ignore_errors=True)
        return True

    def shutdown_all_managed(self) -> None:
        with self._lock:
            ids = list(self._instances.keys())
        for iid in ids:
            self.close_instance(iid)

    def _spawn_managed_chrome(
        self,
        chrome_exe: str,
        port: int,
        user_data_dir: str,
        *,
        headless: bool = False,
    ) -> Optional[int]:
        os.makedirs(user_data_dir, exist_ok=True)
        args = [
            chrome_exe,
            f"--remote-debugging-port={port}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={user_data_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
        ]
        if headless or os.environ.get("SAM_BROWSER_HEADLESS", "").strip() == "1":
            args.extend(["--headless=new", "--disable-gpu"])
        args.append("about:blank")

        creationflags = 0
        if sys.platform == "win32":
            creationflags = (
                getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            )
        try:
            proc = subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                creationflags=creationflags,
            )
            return int(proc.pid)
        except Exception as exc:
            logger.error(f"[BROWSER_LIFECYCLE] Chrome spawn failed: {exc}")
            return None

    def _terminate_managed_pid(self, pid: int) -> None:
        if pid <= 0:
            return
        with self._lock:
            self._managed_pids.discard(pid)
        try:
            import psutil

            if psutil.pid_exists(pid):
                p = psutil.Process(pid)
                if sys.platform == "win32":
                    # Ask Chrome to close gracefully first (WM_CLOSE) so persistent cookies flush to SQLite cleanly
                    try:
                        subprocess.run(
                            ["taskkill", "/PID", str(pid)],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=2,
                        )
                        p.wait(timeout=2.5)
                        return
                    except Exception:
                        pass
                for child in p.children(recursive=True):
                    try:
                        child.terminate()
                    except Exception:
                        pass
                p.terminate()
                try:
                    p.wait(timeout=3.0)
                except Exception:
                    p.kill()
        except Exception:
            try:
                if sys.platform == "win32":
                    subprocess.run(
                        ["taskkill", "/PID", str(pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=3,
                    )
            except Exception:
                pass


def get_browser_lifecycle_manager() -> BrowserLifecycleManager:
    return BrowserLifecycleManager.get_instance()


def focus_managed_browser_window(
    *,
    instance_id: Optional[str] = None,
    pid: Optional[int] = None,
    title_hint: Optional[str] = None,
    page: Optional[Any] = None,
    controller: Optional[Any] = None,
    timeout: float = 2.0,
) -> Dict[str, Any]:
    """
    Activates the owned Playwright tab and brings ONLY the corresponding owned Chrome window
    into the Windows foreground, verifying actual HWND ownership without touching personal Chrome.
    """
    if page is not None and controller is not None and hasattr(controller, "run_on_thread"):
        try:
            def _bring_tab():
                if hasattr(page, "bring_to_front"):
                    page.bring_to_front()
            controller.run_on_thread(_bring_tab)
        except Exception as tab_err:
            logger.debug(f"[BROWSER_FOCUS] Tab bring_to_front note: {tab_err}")

    mgr = get_browser_lifecycle_manager()
    owned_pid = pid
    if not owned_pid:
        with mgr._lock:
            inst = mgr._instances.get(instance_id) if instance_id else None
            if inst is None and mgr._instances:
                for cand in reversed(list(mgr._instances.values())):
                    if cand.sam_owned_process and cand.pid:
                        inst = cand
                        break
            if inst is not None and inst.sam_owned_process and inst.pid:
                owned_pid = inst.pid
            elif len(mgr._managed_pids) == 1:
                owned_pid = next(iter(mgr._managed_pids))

    if sys.platform != "win32":
        return {"verified": True, "status": "NON_WINDOWS_TAB_FOCUSED", "target_pid": owned_pid or 0}

    try:
        from capabilities.browser.drivers.chrome.chrome_window_manager import ChromeWindowManager

        cwm = ChromeWindowManager()
        res = cwm.focus_owned_chrome(owned_pid=owned_pid, title_hint=title_hint, timeout=timeout)
        logger.info(
            f"[BROWSER_FOREGROUND] verified={res.get('verified')} status={res.get('status')} "
            f"target_hwnd={res.get('target_hwnd')} actual_hwnd={res.get('actual_foreground_hwnd')} "
            f"pid={res.get('target_pid')} reason='{res.get('reason')}'"
        )
        return res
    except Exception as exc:
        logger.warning(f"[BROWSER_FOREGROUND] Focus check failed safely: {exc}")
        return {"verified": False, "status": "FOCUS_ERROR", "reason": str(exc), "target_pid": owned_pid or 0}


def get_owned_browser_hwnd(
    *,
    instance_id: Optional[str] = None,
    pid: Optional[int] = None,
    title_hint: Optional[str] = None,
) -> int:
    """Resolves the passive Win32 HWND for a SAM-owned Chrome window without modifying foreground focus."""
    if sys.platform != "win32":
        return 0
    mgr = get_browser_lifecycle_manager()
    owned_pid = pid
    with mgr._lock:
        inst = mgr._instances.get(instance_id) if instance_id else None
        if inst is None and mgr._instances:
            for cand in reversed(list(mgr._instances.values())):
                if cand.sam_owned_process and cand.pid:
                    inst = cand
                    break
        if inst is not None:
            cached_hwnd = getattr(inst, "hwnd", 0)
            if cached_hwnd:
                try:
                    import ctypes as _ct
                    if _ct.windll.user32.IsWindow(_ct.c_void_p(int(cached_hwnd))):
                        return int(cached_hwnd)
                except Exception:
                    pass
            if not owned_pid and getattr(inst, "pid", None):
                owned_pid = inst.pid
        if not owned_pid and len(mgr._managed_pids) == 1:
            owned_pid = next(iter(mgr._managed_pids))
    try:
        from capabilities.browser.drivers.chrome.chrome_window_manager import ChromeWindowManager
        wins = ChromeWindowManager().enumerate_chrome_windows()
        if owned_pid:
            wins = [w for w in wins if w.pid == owned_pid] or wins
        if title_hint:
            t_low = title_hint.lower().strip()
            matched = [w for w in wins if t_low in (w.title or "").lower()]
            if matched:
                wins = matched
        if wins:
            best = max(wins, key=lambda w: (1 if w.is_focused else 0, 1 if not w.is_iconic else 0))
            if inst is not None:
                try:
                    setattr(inst, "hwnd", int(best.hwnd))
                except Exception:
                    pass
            return int(best.hwnd)
    except Exception:
        pass
    return 0


def list_pending_browser_interactions_and_profiles(session_id: Optional[str] = None) -> Dict[str, Any]:
    """Lists unresolved browser PendingInteractions alongside isolated SAM browser profiles."""
    from interaction.pending.pending_interaction import get_pending_interaction_manager

    pim = get_pending_interaction_manager()
    items: List[Dict[str, Any]] = []
    for pi in pim.get_all_active(session_id=session_id):
        if getattr(pi, "resolved", False):
            continue
        if getattr(pi, "workflow_type", "") == "browser" or getattr(pi, "question_type", "") in ("PROFILE_SELECTION", "HUMAN_VERIFICATION", "AUTH_REQUIRED"):
            items.append({
                "interaction_id": getattr(pi, "interaction_id", "") or pi.task_id or pi.goal_id,
                "goal_id": pi.goal_id,
                "task_id": pi.task_id,
                "session_id": pi.session_id,
                "question_type": pi.question_type,
                "question": pi.question,
                "waiting_for": pi.waiting_for,
                "candidates": list(pi.candidates or []),
                "known_entities": dict(getattr(pi, "known_entities", None) or {}),
            })
    store = SAMBrowserProfileStore()
    return {
        "interactions": items,
        "profiles": [p.to_dict() for p in store.list_profiles(ensure_default=True)],
        "preferred_profile_id": store.get_preferred_profile_id(),
        "browser_visibility": store.get_visibility_preference(),
        "execution_visualization": store.get_visualization_preferences(),
    }


def _confirm_via_registered_scheduler(scheduler_step_id: str, scheduler: Any = None) -> bool:
    if scheduler is not None and hasattr(scheduler, "confirm_task"):
        return bool(scheduler.confirm_task(scheduler_step_id))
    fn = _BROWSER_SCHEDULER_CALLBACKS.get("confirm_fn")
    if callable(fn):
        return bool(fn(scheduler_step_id))
    return False


def _reject_via_registered_scheduler(scheduler_step_id: str, reason: str, error_type: str, scheduler: Any = None) -> bool:
    if scheduler is not None and hasattr(scheduler, "reject_task"):
        return bool(scheduler.reject_task(scheduler_step_id, reason=reason, error_type=error_type))
    fn = _BROWSER_SCHEDULER_CALLBACKS.get("reject_fn")
    if callable(fn):
        return bool(fn(scheduler_step_id, reason=reason, error_type=error_type))
    return False


_BROWSER_SCHEDULER_CALLBACKS: Dict[str, Any] = {
    "confirm_fn": None,
    "reject_fn": None,
}


def register_browser_scheduler_callbacks(
    *,
    confirm_fn: Optional[Callable[..., bool]] = None,
    reject_fn: Optional[Callable[..., bool]] = None,
) -> None:
    """Registers scheduler resume/reject callbacks without coupling capabilities/ to orchestration/ or bootstrap/."""
    _BROWSER_SCHEDULER_CALLBACKS["confirm_fn"] = confirm_fn
    _BROWSER_SCHEDULER_CALLBACKS["reject_fn"] = reject_fn


def resolve_pending_browser_interaction(
    *,
    interaction_id: str = "",
    task_id: str = "",
    session_id: Optional[str] = None,
    profile_id: Optional[str] = None,
    remember_preference: bool = False,
    user_response: str = "Done",
    resume_async: bool = True,
    scheduler: Optional[Any] = None,
    caller_trusted: bool = True,
) -> Dict[str, Any]:
    """Resolves a pending browser profile-selection or manual user pause and resumes canonical execution cleanly.

    V2 Security Enforcement (backend-authoritative, never relies on frontend hiding buttons):
    - Rejects untrusted callers (`caller_trusted=False`).
    - Rejects latched Emergency Stop for any non-cancel action (ordinary resume NEVER resets E-Stop).
    - Rejects stale/mismatched `interaction_id`, cross-task mismatches, and cross-session mismatches.
    - Rejects `DismissFalseAlert` unless `question_type == "SUSPECTED_CHALLENGE"` AND
      `reversible_pause` is explicitly True on the persisted context.
    - Rejects resume/dismiss on terminal/cancelled tasks.
    """
    from interaction.pending.pending_interaction import get_pending_interaction_manager

    if not caller_trusted:
        return {"success": False, "error": "UNTRUSTED_CALLER", "resumed": False}

    resp_low = str(user_response or "").strip().lower()
    is_cancel = resp_low in ("cancel", "abort", "reject", "stop")
    is_dismiss_false = resp_low in ("dismissfalsealert", "dismiss_false_alert", "dismiss false alert")

    # Reject non-cancel actions while Emergency Stop is latched
    if not is_cancel:
        try:
            from security.safety_controller import get_safety_controller
            if get_safety_controller().is_emergency_stopped:
                return {
                    "success": False,
                    "error": "EMERGENCY_STOP_LATCHED",
                    "interaction_id": interaction_id,
                    "task_id": task_id,
                    "resumed": False,
                }
        except ImportError:
            pass

    pim = get_pending_interaction_manager()
    pi = pim.get_by_task_id(task_id) if task_id else None
    if pi is None and interaction_id:
        for cand in pim.get_all_active():
            if getattr(cand, "interaction_id", cand.task_id) == interaction_id:
                pi = cand
                break
    if pi is None and not interaction_id and not task_id:
        pi = pim.get_active()

    # Reject explicit stale or mismatched interaction_id / task_id / session_id
    if interaction_id:
        if pi is None or getattr(pi, "interaction_id", pi.task_id) != interaction_id:
            return {
                "success": False,
                "error": "STALE_OR_UNKNOWN_INTERACTION_ID",
                "interaction_id": interaction_id,
                "task_id": task_id,
                "resumed": False,
            }
    if pi is not None and task_id and str(pi.task_id) != str(task_id):
        known_tid = str((getattr(pi, "known_entities", None) or {}).get("browser_task_id") or "")
        if known_tid != str(task_id):
            return {
                "success": False,
                "error": "TASK_ID_MISMATCH",
                "interaction_id": interaction_id,
                "task_id": task_id,
                "resumed": False,
            }
    if pi is not None and session_id:
        pi_sess = str(getattr(pi, "session_id", "") or "")
        if pi_sess and pi_sess != "default_session" and pi_sess != str(session_id):
            return {
                "success": False,
                "error": "SESSION_ID_MISMATCH",
                "interaction_id": interaction_id,
                "task_id": task_id,
                "resumed": False,
            }

    if pi is not None and getattr(pi, "resolved", False):
        return {
            "success": True,
            "already_resolved": True,
            "interaction_id": interaction_id or getattr(pi, "interaction_id", pi.task_id),
            "task_id": task_id or pi.task_id,
            "profile_id": profile_id,
            "remembered": False,
            "resumed": False,
        }

    known = dict(getattr(pi, "known_entities", None) or {}) if pi is not None else {}
    target_task_id = task_id or str(known.get("browser_task_id") or (pi.task_id if pi else "")).strip()
    scheduler_step_id = str(known.get("scheduler_step_id") or "").strip()

    # Backend enforcement: DismissFalseAlert ONLY allowed on reversible SUSPECTED_CHALLENGE!
    if is_dismiss_false:
        qtype = str(getattr(pi, "question_type", "") or "").upper() if pi is not None else ""
        if qtype != "SUSPECTED_CHALLENGE":
            return {
                "success": False,
                "error": "DISMISS_NOT_ELIGIBLE_GENUINE_CHALLENGE",
                "question_type": qtype,
                "interaction_id": interaction_id or (getattr(pi, "interaction_id", pi.task_id) if pi else ""),
                "task_id": target_task_id,
                "resumed": False,
            }

    # Check task state BEFORE mutating/resolving PendingInteraction
    ctx = None
    btm = None
    try:
        from capabilities.browser.task_manager import get_browser_task_manager
        from contracts.browser import BrowserTaskStateEnum
        btm = get_browser_task_manager()
        ctx = btm.state_store.load_browser_task_context(target_task_id) if target_task_id else None
        if ctx is not None:
            if not is_cancel and ctx.status in (
                BrowserTaskStateEnum.CANCELLED,
                BrowserTaskStateEnum.SUCCEEDED,
                BrowserTaskStateEnum.FAILED,
            ):
                return {
                    "success": False,
                    "error": f"TASK_TERMINAL:{ctx.status.value}",
                    "interaction_id": interaction_id or (getattr(pi, "interaction_id", pi.task_id) if pi else ""),
                    "task_id": target_task_id,
                    "resumed": False,
                }
            if is_dismiss_false and not bool((ctx.pending_user_action or {}).get("reversible_pause", False)):
                return {
                    "success": False,
                    "error": "DISMISS_NOT_ELIGIBLE_NON_REVERSIBLE",
                    "interaction_id": interaction_id or (getattr(pi, "interaction_id", pi.task_id) if pi else ""),
                    "task_id": target_task_id,
                    "resumed": False,
                }
    except Exception as exc:
        logger.debug(f"[BROWSER_ROUTER] Pre-resolve context check: {exc}")

    if pi is not None and (not interaction_id or getattr(pi, "interaction_id", pi.task_id) == interaction_id):
        pim.resolve(
            goal_id=pi.goal_id,
            session_id=pi.session_id,
            user_response=profile_id or user_response,
        )

    if profile_id and remember_preference:
        try:
            SAMBrowserProfileStore().set_preferred_profile(profile_id)
        except Exception as exc:
            logger.warning(f"[BROWSER_ROUTER] Failed storing preferred profile '{profile_id}': {exc}")

    resumed_via_scheduler = False
    task_updated = False
    try:
        from contracts.browser import BrowserTaskStateEnum
        if btm is not None and ctx is not None:
            scheduler_step_id = scheduler_step_id or str((ctx.variables or {}).get("scheduler_step_id") or "").strip()
            if profile_id:
                ctx.profile_id = profile_id
            if is_cancel:
                if ctx.status not in (BrowserTaskStateEnum.SUCCEEDED, BrowserTaskStateEnum.FAILED, BrowserTaskStateEnum.CANCELLED):
                    ctx.transition_to(BrowserTaskStateEnum.CANCELLED, reason="Cancelled by user during manual verification")
                ctx.pending_user_action = None
            btm.state_store.save_browser_task_context(ctx)
            task_updated = True
    except Exception as exc:
        logger.debug(f"[BROWSER_ROUTER] Context update on interaction resolve: {exc}")

    if scheduler_step_id:
        try:
            if is_cancel:
                resumed_via_scheduler = _reject_via_registered_scheduler(
                    scheduler_step_id,
                    "User cancelled manual browser intervention",
                    "CancelledError",
                    scheduler=scheduler,
                )
            else:
                resumed_via_scheduler = _confirm_via_registered_scheduler(
                    scheduler_step_id,
                    scheduler=scheduler,
                )
        except Exception as sched_err:
            logger.warning(f"[BROWSER_ROUTER] Scheduler resume dispatch notice: {sched_err}")

    return {
        "success": True,
        "interaction_id": interaction_id or (getattr(pi, "interaction_id", pi.task_id) if pi else ""),
        "task_id": target_task_id,
        "scheduler_step_id": scheduler_step_id,
        "profile_id": profile_id,
        "remembered": bool(profile_id and remember_preference),
        "task_updated": task_updated,
        "resumed": resumed_via_scheduler,
        "cancelled": is_cancel,
        "dismiss_false_alert": is_dismiss_false,
    }


__all__ = [
    "BrowserAttachmentPolicy",
    "BrowserEnvironmentReport",
    "BrowserInstanceProbe",
    "BrowserLifecycleManager",
    "BrowserProfileKind",
    "BrowserSelectionOutcome",
    "ManagedBrowserInstance",
    "SAMBrowserProfile",
    "SAMBrowserProfileStore",
    "focus_managed_browser_window",
    "get_browser_lifecycle_manager",
    "list_pending_browser_interactions_and_profiles",
    "register_browser_scheduler_callbacks",
    "resolve_pending_browser_interaction",
]
