# Phase V4.1 — 01. Owner Failure Root Cause

**Date:** 2026-12-27  
**Source Log Inspected:** `logs/sam.log` (`2026-12-27 15:16:23` – `15:23:06`)  
**Verdict:** All three owner-reported failures were reproduced directly from actual runtime logs and traced to exact production lines — **none** were caused by missing unit tests or STT!

---

## 1. Terminal / Project Status (`req_5e4d79de`, len=46)

- **Observed failure:** Owner asked *"What is the status of my AI Assistant project?"*. SAM replied: *"I’m SAM, your AI desktop assistant. I don’t have a project status to report..."*
- **Actual log evidence (`logs/sam.log` 15:17:06):**
  ```text
  [MainAgent] Layer 1 Match: CHAT (conf=0.98, dur=14.00ms)
  intent_type='CHAT' reason='Deterministic informational / knowledge explanation query'
  [CONTEXT_ENGINE] Assembled ContextPackage for CHAT (tools=0, memory=3, facts=0)
  ```
- **First failing stage:** **`MainAgent` Layer 1 (`agents/main_agent.py:211`)** matched `_INFORMATIONAL_CHAT_PATTERNS` (`^(?:what\s+is|what\s+are|what\s+was|...)`) and bypassed the entire task pipeline.
- **Why V4 missed it:** Phase V4 updated `interaction/routing/layer1_router.py`, **not** `agents/main_agent.py` (the authoritative entry point invoked by `UnifiedInputPipeline`).
- **Additional real bug found during V4.1 live trace:** `FilesystemVerifier` did not handle `files.discover_project` (`data["selected"]["path"]`), returning `"Verification inconclusive"` even after `files.discover_project` succeeded! Fixed in `capabilities/filesystem/verification.py`.

---

## 2. Spotify (`req_bbcef14b`, `"Play Naatu Naatu from RRR"`)

- **Observed failure:** Spotify did not open at all.
- **Actual log evidence (`logs/sam.log` 15:17:34–15:17:37):**
  ```text
  [MainAgent] Layer 1 Match: ACTIONABLE_TASK (conf=0.98)
  planning_ms=2.0ms -> single-step plan: step_1 = spotify.play
  [SpotifyController] play_track failed: SPOTIFY_WINDOW_NOT_FOUND
  Task failed: Spotify playback failed: SPOTIFY_WINDOW_NOT_FOUND
  ```
- **First failing stage:** **`orchestration/planning/planner.py:FAST_ACTION_PATTERNS` + `capabilities/spotify/tools.py:SpotifyPlayTool._do_execute()`**.
  - `FAST_ACTION_PATTERNS` mapped `"open spotify"` AND `"Play <song>"` directly to single-step `spotify.play` (no `desktop.open_app("spotify")` launch prerequisite!).
  - `SpotifyPlayTool._do_execute()` called `get_spotify_hwnd()`, received `None`, and immediately failed with `SPOTIFY_WINDOW_NOT_FOUND` without calling `SpotifyDriver.open()`.

---

## 3. WhatsApp (`req_1c46d40d`, len=36)

- **Observed failure:** Reading messages failed with generic clarification *"Could you please clarify what you would like me to do?"*
- **Actual log evidence (`logs/sam.log` 15:18:09–15:18:10):**
  ```text
  [MainAgent] Local Semantic Match: CLARIFICATION_REQUIRED (conf=0.80, dur=1357.61ms)
  reason='Local semantic routing (Qwen3-4B): '
  question='Could you please clarify what you would like me to do?'
  ```
- **First failing stage:** **`MainAgent` Layer 1 / Layer 1.5 (`agents/main_agent.py`)**.
  - `_DETERMINISTIC_ACTION_PATTERNS` only matched `"send a message to"` / `"whatsapp message to"`, not read/summarize/reply requests.
  - Fallthrough to Qwen3-4B local semantic prompt returned `CLARIFICATION_REQUIRED` with empty reason because the prompt did not classify live local-evidence questions as `ACTIONABLE_TASK`.
- **Additional real safety bug found in `capabilities/whatsapp/driver.py:1281`:** `verify_active_chat(resolved.name, active_title or contact_name)` substituted `contact_name` when `active_title` was unreadable! Now fails closed with `WHATSAPP_ACCESSIBILITY_UNAVAILABLE`.

---

## 4. Shared Infrastructure Bugs Uncovered

1. **`execution/tools/registry.py`**: Missing V4 aliases (`git_inspect`, `discover_project`, `spotify_current_track`, etc.) and domain synonyms (`project`, `repo`, `git`, `branch`, `commit`, `reply`, `unread`, `playing`, etc.), causing `select_relevant_tools()` to prune V4 tools from LLM planning context.
2. **`bootstrap/capabilities.py`**: Missing verifier registrations for `files.discover_project`, `spotify.shortcut`, `spotify.select_result`, and `whatsapp.read_messages`.
3. **`providers/llm/pydantic_ai_adapter.py`**: `SamGatewayModel.request()` ignored `msg.instructions` (PydanticAI v2.x field), dropped `RetryPromptPart` schema feedback and prior `ModelResponse` content on retries, and omitted `response_format={"type": "json_object"}` when `output_tools` was set.
4. **`capabilities/spotify/controller.py`**: `get_playback_state()` returned `"PAUSED"` even when `get_spotify_hwnd()` was `None` (making closed Spotify look `"PAUSED"` with `track=None`!). Added `get_readiness_state()` distinguishing `NOT_RUNNING`, `RUNNING_NO_WINDOW`, `LOGIN_REQUIRED`, `PLAYING`, and `READY_IDLE`, and fixed `get_playback_state()` to return `"NOT_RUNNING"` when closed.
5. **`capabilities/spotify/tools.py`**: `SpotifyPlayTool` passed `"Naatu Naatu from RRR"` as both `query` and `title`, and had `max_retries=1` (causing blind duplicate `SPOTIFY_WINDOW_NOT_FOUND` retries). Fixed `"<track> from <album>"` parsing before constructing `selected_result`, added automatic `SpotifyDriver.open(timeout=8.0)` readiness launch, and set `retry_policy=RetryPolicy(max_retries=0)`.
6. **Raw request persistence note (read-only DB check of `database/memory.db`):**
   - `req_bbcef14b` (`task_c04edc9be4775871ba2ac4caf2e6b703`) **is** persisted with exact goal: `"Play Naatu Naatu from RRR"`.
   - `req_5e4d79de` (`len=46`, `CHAT`) and `req_1c46d40d` (`len=36`, `CLARIFICATION_REQUIRED`) raw request texts were **not** persisted in `canonical_tasks` or `history`; wording was **not** invented.
7. **Background model contention observation (`logs/sam.log` 15:17:32–15:17:35):** `episodic_memory_summarization` (`bg_0fcb9ca1`, `LOCAL_1`, **`2314.1 ms`**) overlapped user request `req_bbcef14b` (accepted `15:17:34.442`). Memory functionality was preserved unchanged.
8. **`interaction/voice/session.py:1934` (logged observation):** Text-submitted responses emit `TTS_PLAYING` with `turn_id=None, response_generation=None`.
