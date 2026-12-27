# Phase V4.3 — Spotify Search & Playback Closure

**Status:** Root causes fixed and verified in unit tests; live owner playback verification pending (`SpotifyLauncher` PID `4684` only, OVMS `8101` stopped).

---

## 1. Exact Failure Reproduced (`req_82244934` & `req_749b024f`)

- Goal: `play naatu naatu`
- Step 1: `desktop.open_app(spotify)` → succeeded (`Launched/Focused spotify`).
- Step 2: `spotify.play(query='naatu naatu')` →
  - `SpotifyPlayTool._do_execute()` fabricated `selected_result={"title": "naatu naatu", "result_type": "TRACK"}` without searching Spotify.
  - `SpotifyController.play_track()` inspected **29 Home Screen Play buttons** (`Play Daily Mix 1`, `Play Daily Mix 2`, `Play Daily Mix 3`), found zero matches, and returned `SPOTIFY_TRACK_PLAYBACK_FAILED`.
  - Scheduler retried step 2 (`attempt_id: ..._step_2_2`) because `Task.retry_policy` defaulted to `max_retries=1` despite `SpotifyPlayTool` declaring `RetryPolicy(max_retries=0)`.
  - Task finalized `PARTIALLY_COMPLETED` with summary **`Launched/Focused spotify`**, hiding the playback failure.

## 2. Fixes Applied

1. **Real Search-Before-Play ([tools.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/spotify/tools.py)):**
   - Ensures Spotify is launched & focused **first** before search/playback.
   - Calls `SpotifyDriver.search_candidates(query)` and normalizes both `dict` and `SpotifySearchResult` objects (`c.to_dict() if hasattr(c, "to_dict") else c`) before passing to `analyze_and_rank_results()`.
   - When real candidates are returned and a match succeeds, passes the real `selected_result` (preserving `uri`, `result_type`, `album_hint`, `target_track`) into `play_track` / `play_album` / `play_playlist`.
   - When candidates are returned and **none match**, fails honestly with `NoResultsFoundError` — never scans unrelated Home Screen `Daily Mix` buttons!
2. **Tool-Level Retry Cap Honored ([scheduler.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/scheduling/scheduler.py)):**
   - `DeterministicScheduler` now caps step `max_retries = min(step_max_retries, tool.retry_policy.max_retries)`.
   - `spotify.play` (`max_retries=0`) is no longer blindly retried.
3. **Honest Partial-Outcome Summaries ([outcome_evaluator.py](file:///c:/Users/kvred/projects/ai-assistant/orchestration/lifecycle/outcome_evaluator.py)):**
   - When `outcome == PARTIALLY_COMPLETED` and `primary_error` exists, summary now reports:
     `"<completed summary>, but could not complete '<goal>': <primary_error>"`

## 3. Automated Test Evidence

- `test_spotify_play_searches_before_playback_and_never_fabricates_on_miss` — **PASSED** (verifies `search_candidates` runs first, real URI passed to `play_track`, and non-matching `Daily Mix 1` returns `NoResultsFoundError` with `play_track` called 0 times).
- `test_partial_outcome_summary_states_goal_failure_honestly` — **PASSED**.
- Live playback metadata/position progression test (closed → open → search → play → album-only → pause → resume) remains **owner-supervised pending** per Section 13.
