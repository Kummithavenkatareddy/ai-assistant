"""
Terminal command execution module.

Supports safe execution of shell commands with risk evaluation,
output capture, and allow/deny lists.
"""

import subprocess
import shlex
from enum import Enum, auto
from typing import Optional

from logs.logger import logger


class RiskLevel(Enum):
    SAFE = auto()       # Read-only, informational (e.g., dir, git status)
    MODERATE = auto()   # Local modifications (e.g., git commit, mkdir)
    DANGEROUS = auto()  # Destructive or remote execution (e.g., git push, rm)


# Denylist commands are completely blocked.
DENYLIST = [
    "rm -rf",
    "del /s",
    "format",
    "shutdown",
    "diskpart",
    "mkfs",
    "passwd",
    "net user",
]

# Allowlist defines the risk level for known commands based on their prefix.
ALLOWLIST: dict[str, RiskLevel] = {
    "git status": RiskLevel.SAFE,
    "git log":    RiskLevel.SAFE,
    "git diff":   RiskLevel.SAFE,
    "git add":    RiskLevel.MODERATE,
    "git commit": RiskLevel.MODERATE,
    "git push":   RiskLevel.DANGEROUS,
    "git pull":   RiskLevel.DANGEROUS,
    "git merge":  RiskLevel.DANGEROUS,
    
    "dir":        RiskLevel.SAFE,
    "ls":         RiskLevel.SAFE,
    "echo":       RiskLevel.SAFE,
    "ping":       RiskLevel.SAFE,
    "ipconfig":   RiskLevel.SAFE,
    "whoami":     RiskLevel.SAFE,
    "python":     RiskLevel.MODERATE,
    "pip":        RiskLevel.MODERATE,
    "npm":        RiskLevel.MODERATE,
    "mkdir":      RiskLevel.MODERATE,
    "del":        RiskLevel.DANGEROUS,
    "rm":         RiskLevel.DANGEROUS,
}

# If a command is not in the allowlist, default to this risk level.
DEFAULT_UNKNOWN_RISK = RiskLevel.DANGEROUS


def evaluate_risk(command: str) -> tuple[bool, RiskLevel, str]:
    """
    Evaluate the risk of a command.
    
    Returns:
        (is_allowed, risk_level, reason_message)
    """
    cmd_lower = command.strip().lower()

    # 1. Check Denylist
    for bad_prefix in DENYLIST:
        if cmd_lower.startswith(bad_prefix):
            logger.warning(f"[Terminal] Command blocked by denylist: {command!r}")
            return False, RiskLevel.DANGEROUS, f"Command '{bad_prefix}' is on the denylist."

    # 2. Check Allowlist (longest prefix match first)
    # Sort prefixes by length descending so "git push" matches before "git"
    sorted_prefixes = sorted(ALLOWLIST.keys(), key=len, reverse=True)
    
    for prefix in sorted_prefixes:
        if cmd_lower.startswith(prefix):
            risk = ALLOWLIST[prefix]
            return True, risk, f"Matched allowlist prefix '{prefix}' ({risk.name})."

    # 3. Default for unknown commands
    logger.info(f"[Terminal] Unknown command '{command}', defaulting to {DEFAULT_UNKNOWN_RISK.name}")
    return True, DEFAULT_UNKNOWN_RISK, "Command not in allowlist, assuming dangerous."


def execute_command(command: str, timeout: int = 30) -> tuple[bool, str]:
    """
    Execute a shell command, capture its output, and return it.
    
    Args:
        command: The command string to run.
        timeout: Maximum execution time in seconds.
        
    Returns:
        (success, output_text)
    """
    logger.info(f"[Terminal] Executing: {command!r}")
    try:
        # shell=True is required on Windows for built-ins like 'dir'
        result = subprocess.run(
            command,
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding='utf-8',
            errors='replace'
        )
        
        success = (result.returncode == 0)
        
        # Combine stdout and stderr
        output = result.stdout.strip()
        if result.stderr.strip():
            output += "\n" + result.stderr.strip()
            
        output = output.strip()
        if not output:
            output = "(No output)"
            
        logger.info(f"[Terminal] Command completed (code={result.returncode})")
        return success, output
        
    except subprocess.TimeoutExpired:
        msg = f"Command timed out after {timeout} seconds."
        logger.error(f"[Terminal] {msg}")
        return False, msg
    except Exception as exc:
        msg = f"Failed to execute command: {exc}"
        logger.error(f"[Terminal] {msg}")
        return False, msg
