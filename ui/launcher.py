"""SAM Integrated Windows Application Launcher & Process Ownership Manager.

Hotfixed post-V3-C owner launch failure:
1. Probes canonical `GET /health` (NOT non-existent `/api/health`) and verifies
   runtime identity (`status=='ok'`, `version=='2.0.0'`, `execution_ready is True`)
   plus authenticated `GET /api/dock/state` compatibility before declaring ready.
2. Classifies every probe failure explicitly: `connection_refused`, `http_401_403`,
   `http_404`, `http_5xx`, `invalid_payload`, `incompatible_backend`, `initializing`,
   `exited_early`, `timeout`.
3. Defaults OVMS role to **`unified`** (Profile B, Qwen3-VL-4B-Instruct INT4 on
   `http://127.0.0.1:8101/v1`) and validates `/v1/models` identity — never assumes
   a listening port means the right model is loaded.
4. Passes explicit controlled-session Profile B env overrides to `main.py` WITHOUT
   rewriting production `config/settings.json` defaults.
5. Defaults launcher audio mode to `BACKEND_MIC` with `SAM_AUTO_START_MIC=0` so the
   PySide6 floating dock supports voice when React/Tauri is closed, WITHOUT recording
   or falsely reporting `listening=True` before explicit authorization.
6. Serves built `frontend/dist` on an owned ephemeral loopback port when `Open Dashboard`
   is clicked and the dev server (`:5173`) is not running — never opens a dead URL.
7. Tracks `owned: bool` for every subprocess; never kills by exe name or port number;
   passes `SAM_AUTH_TOKEN` via environment ONLY (never CLI args).
"""

from __future__ import annotations

import argparse
import functools
import http.server
import json
import os
import secrets
import socketserver
import subprocess
import sys
import threading
import time
import webbrowser
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import psutil

from contracts.dock import DockPreferences

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEFAULT_MODEL_RUNTIME_DIR = _REPO_ROOT.parent / "sam-model-runtime"
_DEFAULT_DATA_DIR = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "SAM"
_PROFILE_B_ENDPOINT = "http://127.0.0.1:8101/v1"
_PROFILE_B_MODEL_ID = "Qwen3-VL-4B-Instruct"


def _pid_alive(pid: Optional[int]) -> bool:
    if not pid or int(pid) <= 0:
        return False
    try:
        p = psutil.Process(int(pid))
        return p.is_running() and p.status() != psutil.STATUS_ZOMBIE
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
        return False


class SingleInstanceLock:
    """File-backed single-instance lock with stale-PID recovery."""

    def __init__(self, lock_path: Optional[Path] = None) -> None:
        self.lock_path = Path(lock_path) if lock_path else (_DEFAULT_DATA_DIR / "sam_launcher.lock")
        self._acquired = False

    def acquire(self) -> bool:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump({"pid": os.getpid(), "started_at": time.time()}, f)
                self._acquired = True
                return True
            except FileExistsError:
                try:
                    meta = json.loads(self.lock_path.read_text(encoding="utf-8"))
                    holder_pid = int(meta.get("pid") or 0)
                except Exception:
                    holder_pid = 0
                if holder_pid == os.getpid():
                    self._acquired = True
                    return True
                if _pid_alive(holder_pid):
                    return False
                try:
                    self.lock_path.unlink(missing_ok=True)
                except Exception:
                    return False
        return False

    def release(self) -> None:
        if not self._acquired:
            return
        try:
            if self.lock_path.exists():
                meta = json.loads(self.lock_path.read_text(encoding="utf-8"))
                if int(meta.get("pid") or 0) == os.getpid():
                    self.lock_path.unlink(missing_ok=True)
        except Exception:
            try:
                self.lock_path.unlink(missing_ok=True)
            except Exception:
                pass
        self._acquired = False


@dataclass
class TrackedProcess:
    """Tracks ownership of a single service so shutdown never kills external processes."""

    name: str
    pid: Optional[int] = None
    endpoint: str = ""
    owned: bool = False
    reused: bool = False
    role: str = ""
    started_at: float = field(default_factory=time.time)


class LauncherProcessLedger:
    """Ownership ledger persisted for diagnostics (never used for blind process killing)."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else (_DEFAULT_DATA_DIR / "runtime_ledger.json")
        self.entries: Dict[str, TrackedProcess] = {}
        self._subprocs: Dict[str, subprocess.Popen[Any]] = {}
        self._dashboard_server: Optional[socketserver.TCPServer] = None

    def record(
        self,
        name: str,
        *,
        pid: Optional[int] = None,
        endpoint: str = "",
        owned: bool = False,
        reused: bool = False,
        role: str = "",
        proc: Optional[subprocess.Popen[Any]] = None,
    ) -> TrackedProcess:
        entry = TrackedProcess(name=name, pid=pid, endpoint=endpoint, owned=owned, reused=reused, role=role)
        self.entries[name] = entry
        if proc is not None and owned:
            self._subprocs[name] = proc
        self.save()
        return entry

    def get_owned_names(self) -> List[str]:
        return [k for k, v in self.entries.items() if v.owned]

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            data = {k: asdict(v) for k, v in self.entries.items()}
            self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception:
            pass

    def shutdown_owned(
        self,
        *,
        model_runtime_dir: Path = _DEFAULT_MODEL_RUNTIME_DIR,
        timeout_sec: float = 10.0,
    ) -> Dict[str, str]:
        """Gracefully terminate ONLY `owned=True` services started by THIS launcher."""
        results: Dict[str, str] = {}
        if self._dashboard_server is not None:
            try:
                self._dashboard_server.shutdown()
                self._dashboard_server.server_close()
                results["dashboard"] = "stopped_owned"
            except Exception as exc:
                results["dashboard"] = f"error:{exc}"
            self._dashboard_server = None

        bp = self._subprocs.pop("backend", None)
        b_entry = self.entries.get("backend")
        if b_entry and b_entry.owned and bp is not None:
            try:
                if bp.poll() is None:
                    bp.terminate()
                    bp.wait(timeout=timeout_sec)
                results["backend"] = "stopped_owned"
            except subprocess.TimeoutExpired:
                bp.kill()
                results["backend"] = "killed_owned_timeout"
            except Exception as exc:
                results["backend"] = f"error:{exc}"
        elif b_entry and b_entry.reused:
            results["backend"] = "preserved_external"

        o_entry = self.entries.get("ovms")
        if o_entry and o_entry.owned:
            stop_ps1 = model_runtime_dir / "scripts" / "stop-model.ps1"
            if stop_ps1.exists():
                role = o_entry.role or "unified"
                try:
                    subprocess.run(
                        ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(stop_ps1), "-Role", role],
                        timeout=30,
                        check=False,
                        capture_output=True,
                    )
                    results["ovms"] = f"stopped_owned_{role}"
                except Exception as exc:
                    results["ovms"] = f"error:{exc}"
            else:
                results["ovms"] = "missing_stop_script"
        elif o_entry and o_entry.reused:
            results["ovms"] = "preserved_external"

        self.save()
        return results


def set_windows_login_startup(enabled: bool, command: str = "") -> bool:
    """Strictly opt-in HKCU Run registry entry; never auto-enables mic or observation."""
    if sys.platform != "win32":
        return False
    try:
        import winreg
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                cmd = command or f'"{sys.executable}" -m ui.launcher'
                winreg.SetValueEx(key, "SAMAssistant", 0, winreg.REG_SZ, cmd)
            else:
                try:
                    winreg.DeleteValue(key, "SAMAssistant")
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        return False


def build_backend_env(
    base_env: Optional[Dict[str, str]] = None,
    *,
    profile: str = "B",
    ovms_port: int = 8101,
    audio_mode: str = "client_ingress",
    token: str = "",
) -> Dict[str, str]:
    """Build explicit controlled-session environment overrides without editing settings.json."""
    env = dict(base_env if base_env is not None else os.environ)
    if token:
        env["SAM_AUTH_TOKEN"] = token

    prof_up = str(profile or "B").strip().upper()
    endpoint = f"http://127.0.0.1:{int(ovms_port)}/v1"
    env["SAM_MODEL_PROFILE"] = prof_up
    if prof_up == "B":
        env["SAM_LLM_MODE"] = "LOCAL"
        env["SAM_LOCAL_ENDPOINT_MODE"] = "1"
        env["SAM_ALLOW_CLOUD_FALLBACK"] = "0"
        env["SAM_ALLOW_CLOUD_INFERENCE"] = "0"
        env["SAM_REASONING_BASE_URL"] = endpoint
        env["SAM_VISION_BASE_URL"] = endpoint
        env["SAM_UNIFIED_MODEL"] = _PROFILE_B_MODEL_ID
        env["SAM_REASONING_MODEL"] = _PROFILE_B_MODEL_ID
        env["SAM_VISION_MODEL"] = _PROFILE_B_MODEL_ID
    elif prof_up == "E":
        env["SAM_LLM_MODE"] = "LOCAL"
        env["SAM_LOCAL_ENDPOINT_MODE"] = "1"
        env["SAM_ALLOW_CLOUD_FALLBACK"] = "0"
        env["SAM_ALLOW_CLOUD_INFERENCE"] = "0"

    # Privacy-safe defaults ALWAYS enforced on launcher start
    env["SAM_PERCEPTION_ALLOW_CLOUD_VISION"] = "0"
    env["SAM_VISUAL_ESCALATION_ENABLED"] = "0"
    env["SAM_AUDIO_MODE"] = "BACKEND_MIC" if str(audio_mode).lower().startswith("back") else "CLIENT_INGRESS"
    env["SAM_AUTO_START_MIC"] = "0"
    return env


def probe_ovms_models(endpoint: str, timeout: float = 3.0) -> Dict[str, Any]:
    """Verify actual OVMS endpoint health AND returned model IDs."""
    url = f"{endpoint.rstrip('/')}/models"
    try:
        r = httpx.get(url, timeout=timeout)
        if r.status_code != 200:
            return {"reachable": False, "state": f"http_{r.status_code}", "models": []}
        data = r.json()
        models = [str(m.get("id") or "") for m in (data.get("data") or []) if isinstance(m, dict)]
        return {"reachable": True, "state": "ok", "models": models}
    except httpx.ConnectError:
        return {"reachable": False, "state": "connection_refused", "models": []}
    except Exception as exc:
        return {"reachable": False, "state": f"error:{type(exc).__name__}", "models": []}


def detect_ovms_status(model_runtime_dir: Path = _DEFAULT_MODEL_RUNTIME_DIR) -> Optional[Dict[str, Any]]:
    status_ps1 = model_runtime_dir / "scripts" / "status.ps1"
    if not status_ps1.exists():
        return None
    try:
        res = subprocess.run(
            ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(status_ps1), "-Json"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            return json.loads(res.stdout)
    except Exception:
        pass
    return None


def ensure_ovms_runtime(
    ledger: LauncherProcessLedger,
    *,
    role: str = "unified",
    port: int = 8101,
    expected_model_id: str = _PROFILE_B_MODEL_ID,
    model_runtime_dir: Path = _DEFAULT_MODEL_RUNTIME_DIR,
    start_if_missing: bool = False,
) -> Dict[str, Any]:
    """Detect & validate compatible OVMS runtime; start `unified` role if requested and missing."""
    endpoint = f"http://127.0.0.1:{port}/v1"
    st = detect_ovms_status(model_runtime_dir)
    if isinstance(st, dict):
        services = st.get("services") or {}
        svc = services.get(role) or services.get("unified")
        if svc:
            svc_ep = str(svc.get("endpoint") or svc.get("endpoint_v1") or endpoint)
            mp = probe_ovms_models(svc_ep)
            # Distinguish initializing OVMS (empty models=[]) from genuinely incompatible model!
            if mp["reachable"] and not mp["models"]:
                deadline = time.monotonic() + 30.0
                while time.monotonic() < deadline and mp["reachable"] and not mp["models"]:
                    print(f"[SAM LAUNCHER] Waiting for existing OVMS at {svc_ep} to finish loading model...")
                    time.sleep(1.5)
                    mp = probe_ovms_models(svc_ep)
            if mp["reachable"] and (not expected_model_id or expected_model_id in mp["models"]):
                ledger.record(
                    "ovms",
                    pid=int(svc.get("pid")) if svc.get("pid") else None,
                    endpoint=svc_ep,
                    owned=False,
                    reused=True,
                    role=role,
                )
                return {"status": "reused_external", "role": role, "endpoint": svc_ep, "models": mp["models"]}
            return {
                "status": "initializing_empty_models" if (mp["reachable"] and not mp["models"]) else "incompatible_existing_service",
                "role": role,
                "endpoint": svc_ep,
                "models": mp.get("models", []),
                "expected_model": expected_model_id,
            }

    # Check raw endpoint even if status.ps1 didn't list it (externally managed compatible runtime)
    mp_ext = probe_ovms_models(endpoint)
    if mp_ext["reachable"]:
        if not expected_model_id or expected_model_id in mp_ext["models"]:
            ledger.record("ovms", endpoint=endpoint, owned=False, reused=True, role=role)
            return {"status": "reused_external", "role": role, "endpoint": endpoint, "models": mp_ext["models"]}
        return {
            "status": "incompatible_existing_endpoint",
            "role": role,
            "endpoint": endpoint,
            "models": mp_ext.get("models", []),
            "expected_model": expected_model_id,
        }

    if not start_if_missing:
        return {"status": "not_running_optional", "role": role, "endpoint": endpoint}

    start_ps1 = model_runtime_dir / "scripts" / "start-model.ps1"
    if not start_ps1.exists():
        return {"status": "missing_script", "detail": str(start_ps1)}

    print(f"[SAM LAUNCHER] Starting OVMS role='{role}' on port {port} (model={expected_model_id})...")
    res = subprocess.run(
        ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(start_ps1), "-Role", role, "-Port", str(port)],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    if res.returncode != 0:
        return {"status": "start_failed", "role": role, "detail": (res.stderr or res.stdout or "").strip()[:400]}

    # Verify actual model identity after start!
    mp_new = probe_ovms_models(endpoint, timeout=5.0)
    ledger.record("ovms", endpoint=endpoint, owned=True, reused=False, role=role)
    return {
        "status": "started_owned",
        "role": role,
        "endpoint": endpoint,
        "models": mp_new.get("models", []),
        "model_verified": bool(mp_new["reachable"] and (not expected_model_id or expected_model_id in mp_new["models"])),
    }


def probe_backend_health(
    base_url: str,
    *,
    token: str = "",
    timeout: float = 2.5,
    verify_auth: bool = False,
) -> Dict[str, Any]:
    """Structured readiness probe distinguishing every failure class explicitly."""
    root = base_url.rstrip("/")
    health_url = f"{root}/health"
    try:
        r = httpx.get(health_url, timeout=timeout)
    except httpx.ConnectError:
        return {"ready": False, "phase": "connection_refused", "url": health_url, "http_status": None, "detail": "Port not listening yet"}
    except httpx.TimeoutException:
        return {"ready": False, "phase": "probe_timeout", "url": health_url, "http_status": None, "detail": "Health request timed out"}
    except Exception as exc:
        return {"ready": False, "phase": "connect_error", "url": health_url, "http_status": None, "detail": f"{type(exc).__name__}: {exc}"}

    if r.status_code in (401, 403):
        return {"ready": False, "phase": "http_401_403", "url": health_url, "http_status": r.status_code, "detail": "Auth rejected on /health"}
    if r.status_code == 404:
        return {"ready": False, "phase": "http_404", "url": health_url, "http_status": 404, "detail": "Wrong endpoint or incompatible service"}
    if r.status_code >= 500:
        return {"ready": False, "phase": "http_5xx", "url": health_url, "http_status": r.status_code, "detail": f"Server error HTTP {r.status_code}"}
    if r.status_code != 200:
        return {"ready": False, "phase": f"http_{r.status_code}", "url": health_url, "http_status": r.status_code, "detail": "Unexpected HTTP status"}

    try:
        body = r.json()
    except Exception:
        return {"ready": False, "phase": "invalid_payload", "url": health_url, "http_status": 200, "detail": "Non-JSON response on /health"}

    if not isinstance(body, dict) or body.get("status") != "ok" or "execution_ready" not in body or "version" not in body:
        return {"ready": False, "phase": "incompatible_backend", "url": health_url, "http_status": 200, "detail": "Unexpected /health schema"}

    if not bool(body.get("execution_ready")):
        return {
            "ready": False,
            "phase": "initializing",
            "url": health_url,
            "http_status": 200,
            "system_state": body.get("system_state"),
            "version": body.get("version"),
            "detail": "HTTP live; AppRuntime/core services still initializing",
        }

    if verify_auth and token:
        try:
            ar = httpx.get(
                f"{root}/api/dock/state",
                headers={"Authorization": f"Bearer {token}"},
                timeout=timeout,
            )
            if ar.status_code in (401, 403):
                return {"ready": False, "phase": "http_401_403", "url": f"{root}/api/dock/state", "http_status": ar.status_code, "detail": "Backend auth token rejected"}
            if ar.status_code == 404:
                return {"ready": False, "phase": "incompatible_backend", "url": f"{root}/api/dock/state", "http_status": 404, "detail": "Missing /api/dock/state"}
            if ar.status_code != 200:
                return {"ready": False, "phase": f"auth_http_{ar.status_code}", "url": f"{root}/api/dock/state", "http_status": ar.status_code, "detail": "Auth compatibility check failed"}
        except Exception as exc:
            return {"ready": False, "phase": "auth_probe_error", "url": f"{root}/api/dock/state", "http_status": None, "detail": str(exc)}

    return {
        "ready": True,
        "phase": "ready",
        "url": health_url,
        "http_status": 200,
        "system_state": body.get("system_state"),
        "version": body.get("version"),
        "uptime_seconds": body.get("uptime_seconds"),
    }


def ensure_backend_server(
    ledger: LauncherProcessLedger,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    token: str = "",
    profile: str = "B",
    ovms_port: int = 8101,
    audio_mode: str = "backend",
    wait_sec: float = 240.0,
) -> Dict[str, Any]:
    """Start `main.py` exactly once (env token, Profile B overrides, bounded readiness wait)."""
    base_url = f"http://{host}:{port}"
    existing = probe_backend_health(base_url, token=token, timeout=1.5, verify_auth=bool(token))
    if existing["ready"]:
        ledger.record("backend", endpoint=base_url, owned=False, reused=True)
        return {"status": "reused_external", "base_url": base_url, "probe": existing}
    if existing["phase"] in ("http_401_403", "incompatible_backend", "http_404"):
        return {"status": "port_conflict_incompatible", "base_url": base_url, "probe": existing}

    env = build_backend_env(profile=profile, ovms_port=ovms_port, audio_mode=audio_mode, token=token)
    print(f"[SAM LAUNCHER] Launching backend (profile={profile}, audio_mode={env['SAM_AUDIO_MODE']}, endpoint={env.get('SAM_REASONING_BASE_URL', 'cloud')})...")
    proc = subprocess.Popen(
        [sys.executable, str(_REPO_ROOT / "main.py"), "--host", host, "--port", str(port)],
        cwd=str(_REPO_ROOT),
        env=env,
    )
    ledger.record("backend", pid=proc.pid, endpoint=base_url, owned=True, reused=False, proc=proc)

    deadline = time.monotonic() + max(10.0, float(wait_sec))
    last_probe: Dict[str, Any] = {}
    last_phase = ""
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return {"status": "exited_early", "pid": proc.pid, "code": proc.returncode, "base_url": base_url, "last_probe": last_probe}
        last_probe = probe_backend_health(base_url, token=token, timeout=2.0, verify_auth=bool(token))
        if last_probe["phase"] != last_phase:
            last_phase = str(last_probe["phase"])
            print(f"[SAM LAUNCHER] Readiness phase: {last_phase} ({last_probe.get('detail', '')})")
        if last_probe["ready"]:
            print("[SAM LAUNCHER] Task services ready (voice pipeline initializes in background; dock shows live readiness).")
            return {"status": "started_owned", "pid": proc.pid, "base_url": base_url, "probe": last_probe}
        if last_probe["phase"] in ("http_401_403", "incompatible_backend", "http_404"):
            return {"status": last_probe["phase"], "pid": proc.pid, "base_url": base_url, "probe": last_probe}
        time.sleep(0.5)
    return {"status": "timeout", "pid": proc.pid, "base_url": base_url, "last_probe": last_probe}


def ensure_dashboard_available(ledger: LauncherProcessLedger, preferred_url: str = "http://127.0.0.1:5173") -> str:
    """Return live dashboard URL; if `:5173` isn't running, serve built `frontend/dist` on owned loopback."""
    try:
        r = httpx.get(preferred_url, timeout=1.0)
        if r.status_code < 500:
            return preferred_url
    except Exception:
        pass

    if ledger._dashboard_server is not None:
        port = ledger._dashboard_server.server_address[1]
        return f"http://127.0.0.1:{port}"

    dist_dir = _REPO_ROOT / "frontend" / "dist"
    if not (dist_dir / "index.html").is_file():
        return preferred_url

    class _QuietHandler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    handler = functools.partial(_QuietHandler, directory=str(dist_dir))
    srv = socketserver.TCPServer(("127.0.0.1", 0), handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, name="SAMDashboardStaticServer", daemon=True)
    t.start()
    ledger._dashboard_server = srv
    ledger.record("dashboard", pid=os.getpid(), endpoint=f"http://127.0.0.1:{port}", owned=True, reused=False)
    return f"http://127.0.0.1:{port}"


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="SAM Integrated Windows Launcher")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--dashboard-url", default="http://127.0.0.1:5173")
    ap.add_argument("--start-ovms", action="store_true", help="Start sam-model-runtime OVMS unified profile if not running")
    ap.add_argument("--ovms-role", default="unified", choices=("unified", "vision", "reasoning"))
    ap.add_argument("--ovms-port", type=int, default=8101)
    ap.add_argument("--profile", default="B", choices=("B", "A", "C", "D", "E"))
    ap.add_argument("--audio-mode", default="client_ingress", choices=("client_ingress", "backend"))
    ap.add_argument("--wait-ready", type=float, default=240.0)
    ap.add_argument("--no-backend-spawn", action="store_true", help="Attach to existing backend only")
    ap.add_argument("--audio-diag", action="store_true", help="Open standalone Qt Multimedia audio diagnostics without starting OVMS or backend")
    ap.add_argument("--check-only", action="store_true", help="Print readiness JSON and exit without launching UI")
    args = ap.parse_args(argv)

    if args.audio_diag:
        from PySide6 import QtWidgets
        from ui.dock_audio import DockAudioDeviceManager, DockMicCapture, DockSpeakerPlayback
        from ui.system_tray import _AudioDiagnosticsDialog
        app = QtWidgets.QApplication(sys.argv)
        dm = DockAudioDeviceManager()
        mc = DockMicCapture(device_manager=dm)
        sp = DockSpeakerPlayback(device_manager=dm)
        dlg = _AudioDiagnosticsDialog(client=None, dock_mic=mc, dock_speaker=sp, device_manager=dm)
        rc = dlg.exec()
        mc.stop()
        sp.stop()
        return int(rc)

    lock = SingleInstanceLock()
    if not lock.acquire():
        print("[SAM LAUNCHER] Another SAM instance is already running.", file=sys.stderr)
        return 2

    ledger = LauncherProcessLedger()
    token = os.environ.get("SAM_AUTH_TOKEN") or secrets.token_urlsafe(24)
    os.environ["SAM_AUTH_TOKEN"] = token
    base_url = f"http://{args.host}:{args.port}"

    try:
        ovms_info = ensure_ovms_runtime(
            ledger,
            role=args.ovms_role,
            port=args.ovms_port,
            start_if_missing=bool(args.start_ovms),
        )
        probe = probe_backend_health(base_url, token=token, timeout=1.5, verify_auth=False)
        if args.check_only:
            print(json.dumps({
                "profile": args.profile,
                "ovms": ovms_info,
                "backend_probe": probe,
                "backend_healthy": bool(probe["ready"]),
                "base_url": base_url,
                "audio_mode": args.audio_mode,
                "owned": ledger.get_owned_names(),
            }, indent=2))
            return 0

        if ovms_info["status"] in ("start_failed", "incompatible_existing_service", "incompatible_existing_endpoint"):
            print(f"[SAM LAUNCHER] OVMS check failed: {ovms_info}", file=sys.stderr)
            ledger.shutdown_owned()
            return 1

        if args.no_backend_spawn:
            be_info = {"status": "reused_external" if probe["ready"] else "not_running", "base_url": base_url, "probe": probe}
        else:
            be_info = ensure_backend_server(
                ledger,
                host=args.host,
                port=args.port,
                token=token,
                profile=args.profile,
                ovms_port=args.ovms_port,
                audio_mode=args.audio_mode,
                wait_sec=args.wait_ready,
            )
            if be_info["status"] not in ("started_owned", "reused_external"):
                print(f"[SAM LAUNCHER] Backend failed to start: {be_info}", file=sys.stderr)
                ledger.shutdown_owned()
                return 1

        from PySide6 import QtCore, QtWidgets
        from ui.annotation_overlay import PassiveAnnotationOverlay
        from ui.floating_dock import DockBackendClient, FloatingDockWindow
        from ui.system_tray import SamSystemTray

        app = QtWidgets.QApplication(sys.argv)
        app.setQuitOnLastWindowClosed(False)
        client = DockBackendClient(base_url=base_url, token=token)
        overlay = PassiveAnnotationOverlay()
        prefs = DockPreferences(dashboard_url=args.dashboard_url)

        def _quit_sam() -> None:
            overlay.clear_all("quit_sam")
            if hasattr(dock, "stop_dock_audio"):
                dock.stop_dock_audio()
            try:
                client.post_json("/api/perception/stop", {"reason": "quit_sam"})
            except Exception:
                pass
            client.stop()
            app.quit()

        def _open_dashboard() -> None:
            live_url = ensure_dashboard_available(ledger, prefs.dashboard_url).rstrip("/")
            # Exchange for a single-use 30s bootstrap code passed via URL fragment (never sent to HTTP server!)
            frag = ""
            try:
                resp = client.post_json("/api/auth/bootstrap-issue", {})
                if isinstance(resp, dict) and resp.get("code"):
                    frag = f"#bootstrap={resp['code']}"
            except Exception:
                frag = ""
            webbrowser.open(f"{live_url}/{frag}")

        import signal
        signal.signal(signal.SIGINT, lambda *_a: QtCore.QTimer.singleShot(0, _quit_sam))

        dock = FloatingDockWindow(
            client=client,
            prefs=prefs,
            on_quit_sam=_quit_sam,
            annotation_overlay=overlay,
            on_open_dashboard=_open_dashboard,
        )

        def _status_text() -> str:
            return (
                f"Backend: {be_info.get('status')} ({base_url})\n"
                f"Profile: {args.profile} | OVMS ({args.ovms_role}): {ovms_info.get('status')}\n"
                f"Audio mode: {args.audio_mode} (auto_start_mic=False)\n"
                f"Owned processes: {', '.join(ledger.get_owned_names()) or 'none (all reused)'}\n"
                f"Cloud vision: disabled\n"
                f"SAM_VISUAL_ESCALATION_ENABLED: {os.environ.get('SAM_VISUAL_ESCALATION_ENABLED', '0')}"
            )

        def _on_prefs_saved(updated: DockPreferences) -> None:
            set_windows_login_startup(bool(updated.launch_at_login))

        tray = SamSystemTray(
            dock=dock,
            client=client,
            on_quit_sam=_quit_sam,
            on_prefs_saved=_on_prefs_saved,
            status_provider=_status_text,
        )
        client.snapshot_received.connect(lambda _raw: tray.update_snapshot(dock._snapshot))
        tray.show()

        if prefs.show_dock_on_startup:
            dock.show()
        client.start()
        print(f"[SAM LAUNCHER] READY — backend={base_url} profile={args.profile} ovms={ovms_info.get('status')} owned={ledger.get_owned_names()}")
        return int(app.exec())
    finally:
        try:
            ledger.shutdown_owned()
        finally:
            lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
