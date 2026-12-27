# Phase V4 — 01. Existing Capability Audit

**Date:** 2026-12-27  
**Base Commit:** `a3600c8` (all changes preserved; zero destructive Git operations)  
**Audio Milestone Status:** Owner completed the physical audio checklist with **11/11 passing checks**; Qt Multimedia dock-owned audio architecture (`CLIENT_INGRESS`, `SAM1`/`SAM2`) is accepted for tested owner scenarios and **not** reopened.

---

## 1. Registered Capabilities, Tools, and Verifiers (Pre-V4 Baseline)

Wired via [`bootstrap/capabilities.py`](../../../bootstrap/capabilities.py):

| Domain | Capability Spec | Registered Tools | Verifier | Resource Lock |
|---|---|---|---|---|
| **Terminal** | `capabilities/terminal/capability.py` (`terminal`) | `terminal.execute` | `TerminalVerifier` (`terminal`, `terminal.execute`) | `["terminal"]` |
| **Filesystem** | `capabilities/filesystem/capability.py` (`filesystem`) | `files.list`, `files.read`, `files.write`, `files.create`, `files.move`, `files.delete` | `FilesystemVerifier` (`file*`, `dir*`, `folder*`) | `["filesystem"]` |
| **Spotify** | `capabilities/spotify/capability.py` (`spotify`) | `spotify.search`, `spotify.select_result`, `spotify.play`, `spotify.shortcut` | `SpotifyVerifier` (`spotify*`) | `["spotify.session"]` |
| **WhatsApp** | `capabilities/whatsapp/capability.py` (`whatsapp`) | `whatsapp.search_contact`, `whatsapp.send_message`, `whatsapp.read_messages` | `WhatsAppVerifier` (`whatsapp*`) | `["whatsapp.session"]` |

---

## 2. Specific Gaps & Defects Found Before V4 Implementation

### V4-A: Filesystem Project Discovery & Terminal
1. **Missing contextual project discovery:** No service discovers local Git projects from natural-language names (`"AI Assistant"`, `"ai-assistant"`, `"AI_Assistant"`, `"my assistant project"`), scans bounded user development roots dynamically via `Path.home()`, skips symlinks/junctions & dependency caches, disambiguates candidates, or caches verified repo context for follow-ups.
2. **Terminal `shell=True` & missing `cwd`/`argv`:** `capabilities/terminal/driver.py:execute_command()` only accepts a shell string with `shell=True` and has no `cwd` parameter or structured `argv` execution.
3. **Terminal tool schema incomplete:** `capabilities/terminal/tools.py:TerminalExecuteTool` lacks `cwd` and `argv` fields.
4. **Terminal policy gaps:** `security/terminal_policy.py` omits safe read-only Git commands (`git branch`, `git remote`, `git rev-parse`, `git show`, `git ls-files`), uses raw `startswith()` without word-boundary checks, and does not block dangerous Git execution/override flags (`--exec`, `--ext-diff`, `--textconv`, `--output`, `-c`).
5. **No structured read-only repository inspector:** Missing helper wrapping `git status --short --branch`, `git branch --show-current`, `git log -5 --oneline`, `git diff --stat`, `git diff --cached --stat`, and `git remote -v` with `-c core.fsmonitor=false -c core.pager=cat --no-ext-diff --no-textconv`.

### V4-B: Spotify
1. **Incomplete capability action specs:** `capabilities/spotify/capability.py` lacks declarations for `next`, `previous`, `restart`, `current_track`, `seek`, `volume`, `shuffle`, and `repeat`.
2. **Album-to-track resolution missing:** `SpotifyController.play_album()` starts the album rather than accepting a requested `target_track` to open the album, inspect its track list, select the matching song, and verify that exact track is playing.
3. **Unverified pause transition:** `SpotifyController.pause()` returns `True, "Paused playback"` immediately after dispatching Space without verifying `PLAYING → PAUSED`.
4. **Unconditional shortcut verification:** `SpotifyVerifier` Strategy 5 (`shortcut`) sets `verified=True` without checking state transition.
5. **Missing explicit controls:** `restart_track()`, structured `get_playback_info()`, Spotify-scoped volume control, and honest `UNSUPPORTED` reporting for `seek`/`shuffle`/`repeat` on desktop-only control.

### V4-C: WhatsApp
1. **Fabricated fallback messages:** `capabilities/whatsapp/driver.py:read_recent_messages()` fabricates `"Hey, where are you?"` when a mock root has no items and returns a synthetic `"No recent text messages found..."` dict with `is_incoming=True` instead of returning `[]`.
2. **Missing contextual reply & approval-binding workflow:** `WhatsAppSendMessageTool` and `security/permission_manager.py` do not distinguish explicit direct new messages from **context-aware replies** (`is_contextual_reply=True`), which must leave the draft unsent and require Permission Centre approval bound to `(recipient, draft, context_hash)`.
3. **Missing low-confidence transcript escalation:** `PermissionManager._evaluate_whatsapp_send_policy()` does not escalate `transcription_confidence < 0.70` to `CONFIRMATION_REQUIRED`.
4. **Missing rewrite/style/exact controls:** `MessageFormatter` lacks `exact=True` verbatim mode, style directives (`formal`, `casual`, `short`), and explicit language-preservation semantics.
5. **Missing untrusted/read-receipt metadata:** `WhatsAppReadMessagesTool` does not tag message content as `untrusted_content=True`, mark `data_boundary="local_only"`, or report read-receipt side effects.
6. **Shell hygiene:** `capabilities/whatsapp/sender.py` invokes `tasklist` with `shell=True`.
7. **Uncertain send outcome caching:** `WhatsAppSendMessageTool` caches successes under `idempotency_key`, but does not record `OUTCOME_UNKNOWN` results to block blind retries.

### V4-D: Routing & Voice Coexistence
1. **Deterministic Layer-1 routing gaps:** `interaction/routing/layer1_router.py` lacks fast-path rules for project status / Git inspection / Spotify playback info & skip / WhatsApp read & reply commands.
2. **Dock-owned playback barge-in awareness:** `interaction/voice/session.py:1356` checks `tts_svc.is_playback_active() or tts_svc.is_speaking()` but omits `bool(self._active_playback_request_id)`, which tracks active dock-owned `CLIENT_INGRESS` playback between `TTS_PLAYING` and `PLAYBACK_COMPLETED`.

---

## 3. Existing Functioning Components Preserved

- Single `AppRuntime`, four agents (`MainAgent`, `PlannerAgent`, `ExecutionAgent`, `VerifierAgent`), `Orchestrator`, `DeterministicScheduler`, `TaskStateStore`, `UnifiedInputPipeline`, `ToolCallingLayer`, `ApprovalManager`, `ConfirmationManager`, `PendingInteractionManager`, `SafetyController`, and Permission Centre.
- Hardened `PathSanitizer` + `ScopedFileSystemPolicy` (Windows DOS device protection, UNC/reparse blocking, `GetFinalPathNameByHandleW` handle check).
- `SpotifyMatcher` scoring/intent engine and Spotify-PID-only window enumeration (prevents controlling unrelated media players).
- `WhatsAppContactResolver` + `WhatsAppVerifier` destination provenance check + group JID trust boundary (`9R-C3`).
- Physically accepted Qt Multimedia dock-owned audio (`CLIENT_INGRESS`, `SAM1`/`SAM2`, `FOLLOW_SYSTEM_DEFAULT`).
