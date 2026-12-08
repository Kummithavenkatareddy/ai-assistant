"""Pure terminal command risk classification policy for SAM.

Contains zero subprocess/process execution or desktop/UI imports so security
evaluators can classify terminal commands without coupling to runtime drivers.
"""

from __future__ import annotations

from enum import Enum, auto
from typing import Dict, Tuple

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
    "reg delete",
    "reg add",
    "bcdedit",
    "sfc",
    "dism",
]

# Shell escape prefixes — block commands that wrap other commands to bypass denylist
SHELL_ESCAPE_PREFIXES = [
    "cmd /c", "cmd.exe /c", "cmd /k", "cmd.exe /k",
    "powershell -c", "powershell.exe -c",
    "powershell -command", "powershell.exe -command",
    "powershell -encodedcommand", "powershell.exe -encodedcommand",
    "pwsh -c", "pwsh.exe -c",
    "pwsh -command", "pwsh.exe -command",
    "bash -c", "sh -c", "wsl",
]

# Dangerous compound operators that chain commands
_COMPOUND_OPERATORS = ["|", "&&", "||", ";", "`", "$("]

# Allowlist defines the risk level for known commands based on their prefix.
ALLOWLIST: Dict[str, RiskLevel] = {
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


def evaluate_risk(command: str) -> Tuple[bool, RiskLevel, str]:
    """Pure evaluation of shell command risk with zero process launches.

    Returns:
        (is_allowed, risk_level, reason_message)
    """
    cmd_lower = str(command or "").strip().lower()

    if not cmd_lower:
        return False, RiskLevel.DANGEROUS, "Empty command is not allowed."

    # 1. Check Denylist
    for bad_prefix in DENYLIST:
        if cmd_lower.startswith(bad_prefix):
            logger.warning(f"[Terminal] Command blocked by denylist: {command!r}")
            return False, RiskLevel.DANGEROUS, f"Command '{bad_prefix}' is on the denylist."

    # 2. Check shell escape prefixes (prevent denylist bypass)
    for escape_prefix in SHELL_ESCAPE_PREFIXES:
        if cmd_lower.startswith(escape_prefix):
            logger.warning(f"[Terminal] Command blocked — shell escape prefix detected: {command!r}")
            return False, RiskLevel.DANGEROUS, f"Shell escape prefix '{escape_prefix}' is blocked for security."

    # 3. Check for compound command operators (prevent chained injection)
    for op in _COMPOUND_OPERATORS:
        if op in str(command):
            logger.warning(f"[Terminal] Command blocked — compound operator '{op}' detected: {command!r}")
            return False, RiskLevel.DANGEROUS, f"Compound operator '{op}' is blocked for security."

    # 4. Check Allowlist (longest prefix match first)
    sorted_prefixes = sorted(ALLOWLIST.keys(), key=len, reverse=True)
    for prefix in sorted_prefixes:
        if cmd_lower.startswith(prefix):
            risk = ALLOWLIST[prefix]
            return True, risk, f"Matched allowlist prefix '{prefix}' ({risk.name})."

    # 5. Default for unknown commands
    logger.info(f"[Terminal] Unknown command '{command}', defaulting to {DEFAULT_UNKNOWN_RISK.name}")
    return True, DEFAULT_UNKNOWN_RISK, "Command not in allowlist, assuming dangerous."
