# Phase V4.1 — 04. Capability Registration and Dispatch Matrix

Verified against live `build_runtime(isolated=True)` (`bootstrap/capabilities.py` + `execution/tools/registry.py`):

| Tool Name | Aliases in `ToolRegistry.ALIAS_MAP` | Domain Synonyms Active | Registered Verifier | Permission Level |
|---|---|---|---|---|
| `files.discover_project` | `discover_project`, `find_project` | `project`, `projects`, `repo`, `repository`, `git`, `discover`, `workspace`, `codebase` | `FilesystemVerifier` (`.git` + `RESOLVED` check) | `READ_ONLY` |
| `terminal.git_inspect` | `git_inspect`, `git_status`, `project_status` | `git`, `branch`, `commit`, `diff`, `staged`, `unstaged`, `status`, `repo`, `repository`, `project`, `changes` | `TerminalVerifier` (`exit_code == 0`) | `READ_ONLY` |
| `terminal.execute` | `terminal_run`, `terminal_execute` | `terminal`, `shell`, `cmd`, `powershell`, `bash`, `command`, `pytest`, `script` | `TerminalVerifier` | Dynamic (`SAFE` / `CONFIRMATION` / `DANGEROUS`) |
| `desktop.open_app` | `open_app`, `launch_app` | `desktop`, `app`, `application`, `window` | `DesktopVerifier` | `SAFE_WRITE` |
| `spotify.search` | `spotify_search` | `spotify`, `music`, `song`, `track`, `album`, `artist` | `SpotifyVerifier` | `READ_ONLY` |
| `spotify.select_result` | `spotify_select_result` | `spotify`, `music`, `song`, `track`, `album` | `SpotifyVerifier` | `READ_ONLY` |
| `spotify.play` | `spotify_play` | `spotify`, `music`, `song`, `track`, `play`, `playlist` | `SpotifyVerifier` | `SAFE_WRITE` |
| `spotify.shortcut` | `spotify_shortcut`, `spotify_next`, `spotify_prev`, `spotify_previous`, `spotify_pause`, `spotify_resume`, `spotify_current_track`, `spotify_restart` | `pause`, `resume`, `skip`, `next`, `previous`, `playing`, `restart`, `volume` | `SpotifyVerifier` (state-checked) | `SAFE_WRITE` |
| `whatsapp.search_contact` | `whatsapp_search`, `whatsapp_search_contact` | `whatsapp`, `contact`, `chat` | `WhatsAppVerifier` | `READ_ONLY` |
| `whatsapp.read_messages` | `whatsapp_read`, `whatsapp_read_messages`, `whatsapp_read_recent`, `whatsapp_summarize` | `message`, `messages`, `unread`, `summarize`, `latest`, `recent` | `WhatsAppVerifier` | `READ_ONLY` |
| `whatsapp.send_message` | `whatsapp_send`, `whatsapp_send_message`, `whatsapp_reply` | `send`, `reply`, `respond`, `whatsapp`, `message` | `WhatsAppVerifier` (destination provenance) | Dynamic (`SAFE_WRITE` / `CONFIRMATION_REQUIRED`) |

## Verified Tool Pruning Output (`select_relevant_tools()`)

- `'What is the status of my AI Assistant project?'` → `['files.discover_project', ..., 'terminal.execute', 'terminal.git_inspect', ...]`
- `'What was my last commit?'` → `['terminal.execute', 'terminal.git_inspect']`
- `'Play Naatu Naatu from RRR'` → `['spotify.play', 'spotify.search', 'spotify.select_result', 'spotify.shortcut']`
- `"Read Rahul's latest WhatsApp messages"` → `['whatsapp.read_messages', 'files.read', 'whatsapp.search_contact', 'whatsapp.send_message', ...]`
