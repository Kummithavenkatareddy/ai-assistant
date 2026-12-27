"""
Terminal command execution module (Phase V4-A hardened).

Supports:
- Structured argument-array execution (`execute_argv`, `shell=False`) with explicit `cwd`
- Safe read-only Git execution (`run_readonly_git`) disabling external diff/textconv/fsmonitor
- High-level read-only repository inspection (`inspect_repository`)
- Backward-compatible `execute_command` with tree-kill timeout/cancellation
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from logs.logger import logger
from security.terminal_policy import (
    ALLOWLIST,
    DEFAULT_UNKNOWN_RISK,
    DENYLIST,
    FORBIDDEN_READONLY_GIT_SUBCOMMANDS,
    READONLY_GIT_SUBCOMMANDS,
    RiskLevel,
    SHELL_ESCAPE_PREFIXES,
    _COMPOUND_OPERATORS,
    evaluate_risk,
)

# Forbidden filenames never listed as handover/docs evidence
_SECRET_NAME_FRAGMENTS = (".env", "secret", "credential", "id_rsa", ".pem", ".key", "token")


def kill_process_tree(pid: int) -> None:
    """Terminates an entire process tree reliably on Windows and POSIX."""
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                check=False,
                timeout=2,
            )
        except Exception as e:
            logger.debug(f"[Terminal] taskkill failed for pid {pid}: {e}")
    else:
        try:
            import signal
            os.killpg(os.getpgid(pid), signal.SIGKILL)
        except Exception as e:
            logger.debug(f"[Terminal] killpg failed for pid {pid}: {e}")


def _wait_process(
    proc: subprocess.Popen,
    label: str,
    timeout: int,
    cancellation_token: Optional[Any],
) -> Tuple[bool, str, int]:
    """Wait on Popen with cooperative cancellation and timeout tree-kill."""
    start_time = time.time()
    poll_interval = 0.05
    while True:
        ret = proc.poll()
        if ret is not None:
            stdout, stderr = proc.communicate()
            success = (ret == 0)
            output = (stdout or "").strip()
            err_clean = (stderr or "").strip()
            if err_clean:
                output = (output + "\n" + err_clean).strip() if output else err_clean
            output = output.strip() or "(No output)"
            logger.info(f"[Terminal] Command completed (code={ret})")
            return success, output, int(ret)

        if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
            logger.warning(f"[Terminal] Command cancelled via token: {label!r}. Terminating PID {proc.pid}")
            kill_process_tree(proc.pid)
            for _pipe in (proc.stdout, proc.stderr):
                try:
                    if _pipe is not None:
                        _pipe.close()
                except Exception:
                    pass
            try:
                proc.kill()
                proc.wait(timeout=0.5)
            except Exception:
                pass
            return False, "Command cancelled by user.", -1

        if (time.time() - start_time) >= timeout:
            logger.error(f"[Terminal] Command timed out after {timeout}s: {label!r}. Terminating PID {proc.pid}")
            kill_process_tree(proc.pid)
            for _pipe in (proc.stdout, proc.stderr):
                try:
                    if _pipe is not None:
                        _pipe.close()
                except Exception:
                    pass
            try:
                proc.kill()
                proc.wait(timeout=0.5)
            except Exception:
                pass
            return False, f"Command timed out after {timeout} seconds.", -2

        time.sleep(poll_interval)


def execute_argv(
    argv: Sequence[str],
    *,
    cwd: Optional[str | Path] = None,
    timeout: int = 30,
    cancellation_token: Optional[Any] = None,
) -> Tuple[bool, str, int]:
    """Execute a structured argument array with ``shell=False`` and explicit ``cwd``."""
    args_list = [str(a) for a in argv]
    if not args_list or not args_list[0].strip():
        return False, "Empty argv is not allowed.", -1
    if any("\x00" in a for a in args_list):
        return False, "Null byte in argv rejected.", -1

    resolved_cwd: Optional[str] = None
    if cwd is not None:
        cwd_path = Path(cwd).resolve()
        if not cwd_path.exists() or not cwd_path.is_dir():
            return False, f"Working directory does not exist: {cwd_path}", -1
        resolved_cwd = str(cwd_path)

    label = " ".join(args_list)
    logger.info(f"[Terminal] Executing argv={args_list!r} cwd={resolved_cwd!r}")
    if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
        return False, "Command cancelled before execution.", -1

    proc = None
    try:
        proc = subprocess.Popen(
            args_list,
            shell=False,
            cwd=resolved_cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return _wait_process(proc, label, timeout=timeout, cancellation_token=cancellation_token)
    except Exception as exc:
        if proc and proc.poll() is None:
            kill_process_tree(proc.pid)
        msg = f"Failed to execute command: {exc}"
        logger.error(f"[Terminal] {msg}")
        return False, msg, -1


def run_readonly_git(
    repo_path: str | Path,
    git_args: Sequence[str],
    *,
    timeout: int = 15,
    cancellation_token: Optional[Any] = None,
) -> Tuple[bool, str, int]:
    """Execute a strictly read-only Git command without shell interpolation.

    Disables external diff, textconv, fsmonitor, and pager helpers.
    Rejects mutating/network subcommands (`fetch`, `pull`, `push`, `reset`,
    `clean`, `checkout`, `commit`, `merge`, `rebase`, `add`, etc.).
    """
    args = [str(a) for a in git_args]
    if not args:
        return False, "Git subcommand is required.", -1

    subcmd = args[0].lower().strip()
    if subcmd in FORBIDDEN_READONLY_GIT_SUBCOMMANDS:
        return False, f"Read-only Git runner blocked mutating/network subcommand '{subcmd}'.", -1
    if subcmd not in READONLY_GIT_SUBCOMMANDS:
        return False, f"Git subcommand '{subcmd}' is not in the read-only allowlist.", -1

    # Reject dangerous flags in caller-supplied git args
    for a in args:
        al = a.lower()
        if al in ("--exec", "--ext-diff", "--textconv", "--upload-pack", "--receive-pack") or al.startswith(("--output=", "--exec=", "-c")):
            return False, f"Dangerous Git option '{a}' blocked in read-only runner.", -1
        if subcmd == "branch" and a in ("-d", "-D", "--delete", "-m", "-M", "--move", "-C", "--copy", "-u", "--set-upstream-to"):
            return False, f"Mutating git branch flag '{a}' blocked in read-only runner.", -1
        if subcmd == "remote" and al in ("add", "remove", "rm", "rename", "set-url", "prune"):
            return False, f"Mutating git remote subcommand '{a}' blocked in read-only runner.", -1

    rp = Path(repo_path).resolve()
    if not rp.exists() or not rp.is_dir():
        return False, f"Repository path does not exist: {rp}", -1
    if not (rp / ".git").exists():
        return False, f"Not a Git repository: {rp}", -1

    safe_cmd: List[str] = [
        "git",
        "--no-pager",
        "-c", "core.fsmonitor=false",
        "-c", "core.pager=cat",
        "-c", "diff.external=",
    ]
    safe_cmd.append(subcmd)
    if subcmd in ("diff", "log", "show"):
        safe_cmd.extend(["--no-ext-diff", "--no-textconv"])
    safe_cmd.extend(args[1:])

    return execute_argv(safe_cmd, cwd=rp, timeout=timeout, cancellation_token=cancellation_token)


def _find_project_artifacts(repo_dir: Path) -> Dict[str, Any]:
    """Read-only bounded scan for handover docs, dependencies, and test reports (no secret reads)."""
    handover_reports: List[str] = []
    dependencies: List[str] = []
    test_reports: List[str] = []

    dep_names = (
        "requirements.txt", "pyproject.toml", "setup.py", "package.json",
        "Cargo.toml", "go.mod", "pom.xml", "build.gradle",
    )
    for name in dep_names:
        if (repo_dir / name).is_file():
            dependencies.append(name)

    for sub in ("docs", "docs/audits"):
        d = repo_dir / sub
        if d.is_dir():
            try:
                for p in sorted(d.rglob("*.md"))[:40]:
                    ln = p.name.lower()
                    if any(s in ln for s in _SECRET_NAME_FRAGMENTS):
                        continue
                    if any(k in ln for k in ("handover", "summary", "report", "audit")):
                        handover_reports.append(str(p.relative_to(repo_dir)).replace("\\", "/"))
            except OSError:
                pass

    for pattern in ("*.xml", "*pytest*", "*report*"):
        for sub in (".", "scratch", "reports"):
            d = repo_dir / sub
            if d.is_dir():
                try:
                    for p in sorted(d.glob(pattern))[:10]:
                        if p.is_file():
                            ln = p.name.lower()
                            if not any(s in ln for s in _SECRET_NAME_FRAGMENTS):
                                rel = str(p.relative_to(repo_dir)).replace("\\", "/")
                                if rel not in test_reports:
                                    test_reports.append(rel)
                except OSError:
                    pass

    return {
        "handover_reports": handover_reports[:20],
        "dependencies": dependencies,
        "test_reports": test_reports[:10],
        "test_reports_note": (
            "Historical report files only; tests were NOT re-run by this inspection."
            if test_reports else "No recent test report files found."
        ),
    }


def inspect_repository(
    repo_path: str | Path,
    *,
    timeout: int = 15,
    cancellation_token: Optional[Any] = None,
    query_kind: str = "full",
) -> Dict[str, Any]:
    """Perform a comprehensive, strictly read-only Git & project inspection."""
    rp = Path(repo_path).resolve()
    qk = str(query_kind or "full").strip().lower()
    ok_status, status_out, status_rc = run_readonly_git(
        rp, ["status", "--short", "--branch"], timeout=timeout, cancellation_token=cancellation_token
    )
    if not ok_status:
        return {
            "ok": False,
            "repo_path": str(rp),
            "error": status_out,
            "exit_code": status_rc,
        }

    ok_branch, branch_out, _ = run_readonly_git(rp, ["branch", "--show-current"], timeout=timeout, cancellation_token=cancellation_token)
    ok_log, log_out, _ = run_readonly_git(rp, ["log", "-5", "--oneline"], timeout=timeout, cancellation_token=cancellation_token)
    if qk in ("full", "diff"):
        ok_diff, diff_out, _ = run_readonly_git(rp, ["diff", "--stat"], timeout=min(timeout, 8), cancellation_token=cancellation_token)
        ok_staged, staged_out, _ = run_readonly_git(rp, ["diff", "--cached", "--stat"], timeout=min(timeout, 8), cancellation_token=cancellation_token)
    else:
        ok_diff, diff_out = False, ""
        ok_staged, staged_out = False, ""
    if qk in ("full", "remotes"):
        ok_remote, remote_out, _ = run_readonly_git(rp, ["remote", "-v"], timeout=timeout, cancellation_token=cancellation_token)
    else:
        ok_remote, remote_out = False, ""

    staged_files: List[str] = []
    unstaged_files: List[str] = []
    untracked_files: List[str] = []
    branch_header = ""

    for line in status_out.splitlines():
        if line.startswith("##"):
            branch_header = line[2:].strip()
            continue
        if len(line) < 3:
            continue
        xy = line[:2]
        fname = line[3:].strip()
        if xy == "??":
            untracked_files.append(fname)
        else:
            if xy[0] != " ":
                staged_files.append(fname)
            if xy[1] != " ":
                unstaged_files.append(fname)

    is_clean = not (staged_files or unstaged_files or untracked_files)
    commits = [ln.strip() for ln in log_out.splitlines() if ln.strip() and ln.strip() != "(No output)"] if ok_log else []
    artifacts = _find_project_artifacts(rp)

    return {
        "ok": True,
        "repo_path": str(rp),
        "repo_name": rp.name,
        "branch": branch_out.strip() if ok_branch and branch_out != "(No output)" else "(detached)",
        "branch_header": branch_header,
        "is_clean": is_clean,
        "status_short": status_out,
        "staged_files": staged_files,
        "unstaged_files": unstaged_files,
        "untracked_files": untracked_files,
        "latest_commit": commits[0] if commits else None,
        "latest_commits": commits,
        "diff_stat": diff_out if ok_diff else "",
        "staged_diff_stat": staged_out if ok_staged else "",
        "remotes": remote_out if ok_remote and remote_out != "(No output)" else "",
        "ahead_behind_note": "Based on locally available Git refs (no fetch/pull was performed).",
        "exit_code": 0,
        "untrusted_content": True,
        **artifacts,
    }


def execute_command(
    command: str,
    timeout: int = 30,
    cancellation_token: Optional[Any] = None,
    cwd: Optional[str | Path] = None,
) -> tuple[bool, str]:
    """Execute a shell command string (backward-compatible), with optional explicit cwd."""
    logger.info(f"[Terminal] Executing: {command!r} cwd={cwd!r}")
    if cancellation_token and getattr(cancellation_token, "is_cancelled", False):
        return False, "Command cancelled before execution."

    resolved_cwd: Optional[str] = None
    if cwd is not None:
        cwd_path = Path(cwd).resolve()
        if not cwd_path.exists() or not cwd_path.is_dir():
            return False, f"Working directory does not exist: {cwd_path}"
        resolved_cwd = str(cwd_path)

    proc = None
    try:
        proc = subprocess.Popen(
            command,
            shell=True,
            cwd=resolved_cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        ok, output, _ = _wait_process(proc, command, timeout=timeout, cancellation_token=cancellation_token)
        return ok, output
    except Exception as exc:
        if proc and proc.poll() is None:
            kill_process_tree(proc.pid)
        msg = f"Failed to execute command: {exc}"
        logger.error(f"[Terminal] {msg}")
        return False, msg


__all__ = [
    "ALLOWLIST",
    "DEFAULT_UNKNOWN_RISK",
    "DENYLIST",
    "RiskLevel",
    "SHELL_ESCAPE_PREFIXES",
    "_COMPOUND_OPERATORS",
    "evaluate_risk",
    "execute_argv",
    "execute_command",
    "inspect_repository",
    "kill_process_tree",
    "run_readonly_git",
]
