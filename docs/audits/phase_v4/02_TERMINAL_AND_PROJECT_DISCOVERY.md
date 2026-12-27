# Phase V4-A — 02. Terminal and Contextual Project Discovery

## 1. Contextual Project Discovery (`capabilities/filesystem/project_discovery.py`)

Implemented `discover_project()` and `FileDiscoverProjectTool` (`files.discover_project`) registered in `bootstrap/capabilities.py` and `capabilities/filesystem/capability.py`:

- **Normalized matching:** `normalize_project_tokens()` handles camelCase, hyphens, underscores, and natural-language filler (`"AI Assistant"`, `"ai-assistant"`, `"AI_Assistant"`, `"What is the status of my AI Assistant project?"`, `"my assistant project"`).
- **Dynamic user-profile roots:** Uses `Path.home()` dynamically to search `projects`, `Projects`, `repos`, `source/repos`, `workspace`, `workspaces`, `dev`, `code`, `Documents`, and `Desktop` — zero hardcoded username or repository path.
- **Bounded & safe traversal:**
  - Defaults: `max_depth=3`, `max_entries=2000`, `timeout_sec=5.0`.
  - Skips dependency/cache/OS directories (`node_modules`, `.venv`, `venv`, `__pycache__`, `dist`, `build`, `AppData`, `.ssh`, `.aws`, `.gnupg`, `database`, etc.).
  - Never follows symlinks or NTFS junctions (`is_reparse_point()`).
  - Never reads secrets (`.env`, `*.pem`, `*.key`, `credentials*`, `memory.db`, `contacts.db`).
  - Reads at most `4096` bytes of README strictly as **untrusted disambiguation metadata** (`untrusted_metadata=True`).
- **Ambiguity protection:** Single-word overlap on multi-word queries is capped (`<= 0.55`); close competitors or weak matches return `AMBIGUOUS` with a targeted `clarification_question` rather than guessing.
- **Session follow-up context:** `ProjectContextCache` stores the verified repo path per session so follow-up commands (`"What was the last commit?"`) reuse verified context without rescanning, and automatically invalidates deleted/reparse targets.

## 2. Hardened Terminal Policy (`security/terminal_policy.py`)

- Added word-boundary prefix matching (`_has_word_boundary_prefix()`) so `"echox"` never matches SAFE `"echo"`.
- Added read-only Git allowlist entries: `git branch`, `git remote`, `git rev-parse`, `git show`, `git ls-files` (alongside `git status`, `git log`, `git diff`).
- Added explicit dangerous classifications for `git fetch`, `git pull`, `git reset`, `git clean`, `git checkout`, `git rebase`, `git push`, `git merge`.
- Blocked control characters/newlines (`\x00`, `\n`, `\r`) and dangerous Git flags (`--exec`, `--ext-diff`, `--textconv`, `--upload-pack`, `--receive-pack`, `--output=`, `-c`).
- Mutating `git branch` flags (`-d/-D/-m/-M/-C/-u`) escalate to `MODERATE` (confirmation required); mutating `git remote` subcommands (`add/rm/set-url/prune`) classify as `DANGEROUS`.

## 3. Structured `argv` & Read-Only Git Runner (`capabilities/terminal/driver.py`, `tools.py`)

- Added `execute_argv(argv, cwd=..., timeout=..., cancellation_token=...)` using `subprocess.Popen(..., shell=False, cwd=...)` with process-tree termination on timeout or cancellation.
- Added `run_readonly_git(repo_path, git_args, ...)` enforcing:
  - `READONLY_GIT_SUBCOMMANDS` allowlist and explicit rejection of `FORBIDDEN_READONLY_GIT_SUBCOMMANDS`.
  - Safe Git options: `--no-pager -c core.fsmonitor=false -c core.pager=cat -c diff.external=` plus `--no-ext-diff --no-textconv` for `diff`/`log`/`show`.
- Added `inspect_repository(repo_path)` and registered `TerminalGitInspectTool` (`terminal.git_inspect`, `READ_ONLY`), returning structured:
  - `branch`, `branch_header`, `is_clean`, `status_short`
  - `staged_files`, `unstaged_files`, `untracked_files`
  - `latest_commit`, `latest_commits`, `diff_stat`, `staged_diff_stat`, `remotes`
  - `ahead_behind_note` (explicitly stating local refs only — zero automatic `fetch`/`pull`)
  - Bounded discovery of `handover_reports`, `dependencies`, and `test_reports` (with explicit note that historical XML/reports do **not** mean tests were re-run)
  - `untrusted_content=True` on repository output and `untrusted_output=True` on `TerminalExecuteTool`.
- Extended `TerminalExecuteTool` with optional `cwd` and `argv` (re-validating risk before dispatch).
