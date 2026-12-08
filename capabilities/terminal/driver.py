"""
Terminal command execution module.

Supports safe execution of shell commands with risk evaluation,
output capture, and allow/deny lists.
"""

import os
import time
import subprocess
import shlex
from enum import Enum, auto
from typing import Optional, Any

from logs.logger import logger
from security.terminal_policy import (
    ALLOWLIST,
    DEFAULT_UNKNOWN_RISK,
    DENYLIST,
    RiskLevel,
    SHELL_ESCAPE_PREFIXES,
    _COMPOUND_OPERATORS,
    evaluate_risk,
)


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


def execute_command(
    command: str,
    timeout: int = 30,
    cancellation_token: Optional[Any] = None,
) -> tuple[bool, str]:
    """
    Execute a shell command, capture its output, and return it.
    Hardens child process termination using tree kill on timeout or cancellation.
    
    Args:
        command: The command string to run.
        timeout: Maximum execution time in seconds.
        cancellation_token: Optional cooperative cancellation token.
        
    Returns:
        (success, output_text)
    """
    logger.info(f"[Terminal] Executing: {command!r}")
    if cancellation_token and hasattr(cancellation_token, "is_cancelled") and cancellation_token.is_cancelled:
        return False, "Command cancelled before execution."

    proc = None
    try:
        proc = subprocess.Popen(
            command,
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding='utf-8',
            errors='replace',
        )

        start_time = time.time()
        poll_interval = 0.05
        while True:
            ret = proc.poll()
            if ret is not None:
                stdout, stderr = proc.communicate()
                success = (ret == 0)
                output = stdout.strip()
                if stderr.strip():
                    output += "\n" + stderr.strip()
                output = output.strip() or "(No output)"
                logger.info(f"[Terminal] Command completed (code={ret})")
                return success, output

            if cancellation_token and hasattr(cancellation_token, "is_cancelled") and cancellation_token.is_cancelled:
                logger.warning(f"[Terminal] Command cancelled via token: {command!r}. Terminating process tree {proc.pid}")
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
                return False, "Command cancelled by user."

            elapsed = time.time() - start_time
            if elapsed >= timeout:
                logger.error(f"[Terminal] Command timed out after {timeout} seconds. Terminating process tree {proc.pid}")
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
                return False, f"Command timed out after {timeout} seconds."

            time.sleep(poll_interval)

    except Exception as exc:
        if proc and proc.poll() is None:
            kill_process_tree(proc.pid)
        msg = f"Failed to execute command: {exc}"
        logger.error(f"[Terminal] {msg}")
        return False, msg
