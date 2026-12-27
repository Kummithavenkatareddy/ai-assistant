# Phase V4-B — 03. Spotify Capability Implementation

## 1. Files Updated

- [`capabilities/spotify/capability.py`](../../../capabilities/spotify/capability.py)
- [`capabilities/spotify/controller.py`](../../../capabilities/spotify/controller.py)
- [`capabilities/spotify/tools.py`](../../../capabilities/spotify/tools.py)
- [`capabilities/spotify/verification.py`](../../../capabilities/spotify/verification.py)

## 2. Improvements Implemented

1. **Complete Capability Action Specs:** Declared `next`, `previous`, `restart`, `current_track`, `volume`, `seek`, `shuffle`, and `repeat` alongside existing `open`, `verify_ready`, `search`, `play`, `pause`, `resume`, and `verify_playback`.
2. **Verified Pause Transition:** `SpotifyController.pause()` now polls `get_playback_state()` (up to 2.0s) after dispatching Space and returns `PAUSE_UNVERIFIED` (`success=False`) if playback remains active instead of claiming success unconditionally.
3. **Album → Specific Track Resolution:** `SpotifyController.play_album(..., target_track=...)` (wired from `SpotifyPlayTool`) opens the album URI, inspects & selects the requested track via `select_and_play_track_uia()`, waits for playback, and fails honestly with `SPOTIFY_ALBUM_TRACK_NOT_FOUND` or `SPOTIFY_WRONG_ALBUM_TRACK_PLAYING` if the requested song is not actually playing. Merely opening an album never counts as success.
4. **Spotify-Only Playback Info & App-Scoped Volume:**
   - `get_playback_info()` enumerates only Spotify PID windows (`spotify_pid_verified=True`, `source="spotify_window"`) — never queries or controls unrelated media players (VLC, Chrome YouTube, etc.).
   - `set_spotify_volume()` dispatches Spotify-window hotkeys only (`scope="spotify_app_only"`, `system_volume_changed=False`) and never alters Windows master volume.
5. **Honest Unsupported Controls:** `seek`, `shuffle`, and `repeat` return `SPOTIFY_UNSUPPORTED_CONTROL` (`success=False`) rather than faking state changes without Spotify Web API access.
6. **Active Shortcut Verification:** Updated `SpotifyVerifier` Strategy 5 (`shortcut`) to verify real `PAUSED` / `PLAYING` transitions, active track existence on skip, `spotify_pid_verified` for `current_track`, and `spotify_app_only` scope for volume adjustments.

## 3. Preserved Boundaries

- Existing `SpotifyMatcher` scoring/intent parsing and Spotify window PID filtering remain intact.
- No new Spotify client, OAuth flow, download capability, or system-volume mutation introduced.
- Note: Full live playback-position progression (`seek`/ms position) requires Spotify Web API or WinRT SMTC integration; honestly reported as `position_supported=False` in the current desktop-only adapter.
