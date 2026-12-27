# Phase V3-C — 02. System Tray and Startup Preferences

**Status:** Implemented (`ui/system_tray.py`, `contracts/dock.py`, `server/router.py`, `ui/launcher.py`)

## 1. Windows System Tray (`ui/system_tray.py:SamSystemTray`)

Built with lightweight `PySide6.QtWidgets.QSystemTrayIcon` reusing SAM's blue `S` orb icon and the single authenticated `DockBackendClient`. The tray is a thin view/control surface over SAM's **single** backend runtime — never a second runtime.

| Menu Item | Action | Safety Guarantee |
|---|---|---|
| **Show / Hide Dock** | Toggles `FloatingDockWindow` visibility | Hiding never stops SAM or cancels tasks |
| **Open Dashboard** | Opens `dashboard_url` (`http://127.0.0.1:5173`) | Closing dashboard never cancels tasks |
| **Pending Requests (N)** | Shows live unresolved count, opens Permission Centre on dock | Never approves or dismisses automatically |
| **Microphone Settings** | Opens dashboard `#settings-voice` route | Never enables listening automatically |
| **Runtime Status** | Displays backend, OVMS, owned processes, cloud-vision & escalation flags | Read-only snapshot |
| **Run Safety Diagnostics** | Opens 12-check guided physical checklist + `scratch/physical_safety_fixture.html` | All 12 checkboxes start **unchecked**; zero auto-pass |
| **Preferences** | Opens opt-in startup & passive display toggles dialog | Never persists permissions or enables mic/observation |
| **Emergency Stop** | `POST /api/safety/emergency-stop` | Preserves existing latch semantics; ordinary actions NEVER reset |
| **Quit SAM** | Runs controlled launcher shutdown | Stops only `owned=True` processes; clears overlays |

Tray icon color reflects authoritative status:
- Blue (`#2563EB`): normal / idle / running
- Amber (`#F59E0B`): `Pending Requests > 0` or `WAITING_FOR_USER`
- Red (`#EF4444`): `emergency_stopped`

Verified in `tests/ui/test_v3c_launcher_tray_and_integration.py::test_system_tray_menu_items_and_safety_diagnostics_unchecked`.

## 2. Opt-In Startup Preferences (`contracts/dock.py:DockPreferences`)

| Field | Default | Meaning |
|---|---:|---|
| `launch_at_login` | **`False`** | Strictly opt-in Windows `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` entry (`SAMAssistant`) |
| `show_dock_on_startup` | `True` | Show compact floating dock pill when SAM launches |
| `restore_dock_position` | `True` | Restore last valid monitor/work-area position |
| `open_dashboard_on_demand` | `True` | Do not force browser dashboard tab open on startup |
| `auto_start_mic` | **`False`** | Fail-safe: never automatically enables microphone listening |
| `auto_start_observation` | **`False`** | Fail-safe: never automatically enables screen observation |
| `show_virtual_cursor` | `True` | Passive virtual cursor toggle |
| `show_target_highlights` | `True` | Passive target outline/highlight/click-ring toggle |
| `show_contextual_feedback` | `True` | Passive contextual card label toggle |

Persisted via existing `/api/dock/preferences` (`server/router.py:1453–1503`). `_PreferencesDialog._save()` explicitly forces `"auto_start_mic": False` and `"auto_start_observation": False`.
