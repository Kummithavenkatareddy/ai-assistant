# Spotify, Desktop, Filesystem & IDE Capability Consolidation Report (`9R-C8`)

**Phase:** `9R-C8`

---

## 1. Spotify Capability (`capabilities/spotify/` — `9` `.py` Files)

- **Modules:** `__init__.py` (re-exporting `SpotifyDriver` & public API), `capability.py` (`get_spotify_capability()`), `controller.py`, `driver.py` (`SpotifyController`, `SpotifyDriver`, `SpotifyWebAPI`), `matcher.py`, `shortcuts.py` (`SpotifyShortcut`, `SpotifyShortcutsManager`), `tools.py` (`spotify.search`, `spotify.select_result`, `spotify.play`, `spotify.shortcut`), `verification.py` (`SpotifyVerifier`), `workflow.py`.
- **Cycle Elimination:** Decoupled `capabilities/spotify/controller.py <-> capabilities/spotify/shortcuts.py` mutual import cycle via callback/boundary extraction (`0` Spotify SCCs in AST verification).
- **Fail-Closed Verification:** When `SpotifyDriver.get_playing_track()` returns `"None"` ("no active playback detected"), `SpotifyVerifier.verify()` returns `verified=False`, `verification_status="UNAVAILABLE"`.

---

## 2. Desktop Capability (`capabilities/desktop/` — `18` `.py` Files)

- **Modules:** `tools.py` (`desktop.open_app`, `desktop.window_control`, `desktop.media_control`), `capability.py` (`get_desktop_capability()`), `router.py` (`DesktopAutomationRouter`, `AutomationRegistry`), `app_actions.py`, `engine.py`, `native.py`, `uia.py`, `vision.py`, `keyboard.py`, `mouse.py`, `window.py`, `queue.py`, `rollback.py`, `safety.py`, `validator.py`, `verification.py` (`DesktopVerifier`, `verify_active_app`), `whatsapp.py`.
- **Desktop 5-Node Cycle Broken:** Separated router discovery (`router.py`) dynamically from static mutual driver imports, collapsing the legacy 5-node desktop SCC (`0` internal desktop-only SCCs).

---

## 3. Filesystem Capability (`capabilities/filesystem/` — `6` `.py` Files)

- **Modules:** `__init__.py`, `capability.py` (`get_filesystem_capability()`), `tools.py` (`files.list`, `files.read`, `files.write`, `files.create`, `files.move`, `files.delete`), `safe_writer.py`, `path_sanitizer.py` (`PathSanitizer`, `PathTraversalError`, `ForbiddenPathError`), `verification.py` (`FilesystemVerifier`).
- **Policy Separation Preserved:** Core path permission rules remain cleanly isolated inside `security/filesystem_policy.py` (`ScopedFileSystemPolicy`, `FilePermissionScope`, `WINDOWS_RESERVED_NAMES`).
- **Verifier Mapping Fix:** Registered `"files"` alongside `"file"`, `"filesystem"`, etc. inside [`bootstrap/capabilities.py`](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/capabilities.py) so `VerificationRegistry.get_verifier("files.write")` resolves to `FilesystemVerifier` rather than falling back to `DesktopVerifier`.

---

## 4. VS Code, Antigravity & Utilities (`capabilities/{vscode,antigravity,utilities}/`)

- **`capabilities/vscode/` (`3` `.py` Files):** `get_vscode_capability()`, `VSCodeOpenWorkspaceTool` (`vscode.open_workspace`), `VSCodeGetStatusTool` (`vscode.get_status`).
- **`capabilities/antigravity/` (`3` `.py` Files):** `get_antigravity_capability()`, `AntigravityStatusTool` (`antigravity.status`).
- **`capabilities/utilities/` (`3` `.py` Files):** `get_utilities_capability()`, `WeatherQueryTool` (`weather.query` in `weather.py` — offline curated profiles verified end-to-end through `ToolCallingLayer`).
