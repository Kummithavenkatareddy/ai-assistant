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
    "git branch": RiskLevel.SAFE,
    "git remote": RiskLevel.SAFE,
    "git rev-parse": RiskLevel.SAFE,
    "git show":   RiskLevel.SAFE,
    "git ls-files": RiskLevel.SAFE,
    "git add":    RiskLevel.MODERATE,
    "git commit": RiskLevel.MODERATE,
    "git push":   RiskLevel.DANGEROUS,
    "git pull":   RiskLevel.DANGEROUS,
    "git fetch":  RiskLevel.DANGEROUS,
    "git reset":  RiskLevel.DANGEROUS,
    "git clean":  RiskLevel.DANGEROUS,
    "git checkout": RiskLevel.DANGEROUS,
    "git rebase": RiskLevel.DANGEROUS,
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

# Dangerous Git flags that can execute external helpers or overwrite files
_DANGEROUS_GIT_FLAGS = (
    "--exec",
    "--ext-diff",
    "--textconv",
    "--upload-pack",
    "--receive-pack",
    "--output=",
    "-c ",
    "-c=",
)

# Strictly read-only Git subcommands permitted without mutating repo or contacting remotes
READONLY_GIT_SUBCOMMANDS = frozenset({
    "status", "log", "diff", "branch", "remote", "rev-parse", "show", "ls-files",
})

# Mutating or network Git subcommands blocked in read-only inspection paths
FORBIDDEN_READONLY_GIT_SUBCOMMANDS = frozenset({
    "fetch", "pull", "push", "checkout", "switch", "reset", "clean",
    "commit", "merge", "rebase", "add", "rm", "mv", "stash", "tag",
    "clone", "init", "config", "cherry-pick", "revert", "am", "apply",
})

# If a command is not in the allowlist, default to this risk level.
DEFAULT_UNKNOWN_RISK = RiskLevel.DANGEROUS


def _has_word_boundary_prefix(cmd_lower: str, prefix: str) -> bool:
    """Return True iff cmd_lower equals prefix or is followed by whitespace."""
    if cmd_lower == prefix:
        return True
    if cmd_lower.startswith(prefix) and len(cmd_lower) > len(prefix):
        nxt = cmd_lower[len(prefix)]
        return nxt.isspace()
    return False


def evaluate_risk(command: str) -> Tuple[bool, RiskLevel, str]:
    """Pure evaluation of shell command risk with zero process launches.

    Returns:
        (is_allowed, risk_level, reason_message)
    """
    cmd_str = str(command or "").strip()
    cmd_lower = cmd_str.lower()

    if not cmd_lower:
        return False, RiskLevel.DANGEROUS, "Empty command is not allowed."

    if "\x00" in cmd_str or "\n" in cmd_str or "\r" in cmd_str:
        return False, RiskLevel.DANGEROUS, "Control characters or newlines are blocked in commands."

    # 1. Check Denylist (word-boundary safe)
    for bad_prefix in DENYLIST:
        if _has_word_boundary_prefix(cmd_lower, bad_prefix):
            logger.warning(f"[Terminal] Command blocked by denylist: {command!r}")
            return False, RiskLevel.DANGEROUS, f"Command '{bad_prefix}' is on the denylist."

    # 2. Check shell escape prefixes (prevent denylist bypass)
    for escape_prefix in SHELL_ESCAPE_PREFIXES:
        if _has_word_boundary_prefix(cmd_lower, escape_prefix):
            logger.warning(f"[Terminal] Command blocked — shell escape prefix detected: {command!r}")
            return False, RiskLevel.DANGEROUS, f"Shell escape prefix '{escape_prefix}' is blocked for security."

    # 3. Check for compound command operators (prevent chained injection)
    for op in _COMPOUND_OPERATORS:
        if op in cmd_str:
            logger.warning(f"[Terminal] Command blocked — compound operator '{op}' detected: {command!r}")
            return False, RiskLevel.DANGEROUS, f"Compound operator '{op}' is blocked for security."

    # 4. Block dangerous Git flags that invoke external helpers / config injection
    if _has_word_boundary_prefix(cmd_lower, "git"):
        for flag in _DANGEROUS_GIT_FLAGS:
            if flag in cmd_lower:
                logger.warning(f"[Terminal] Dangerous Git flag '{flag}' blocked: {command!r}")
                return False, RiskLevel.DANGEROUS, f"Dangerous Git flag '{flag.strip()}' is blocked for security."
        # Disallow mutating flags on branch/remote commands when claiming SAFE read-only
        tokens = cmd_lower.split()
        if len(tokens) >= 2 and tokens[1] == "branch":
            if any(t in ("-d", "-D", "--delete", "-m", "-M", "--move", "-c", "-C", "--copy", "--set-upstream-to", "-u") for t in tokens[2:]):
                return True, RiskLevel.MODERATE, "Mutating git branch flag requires confirmation."
        if len(tokens) >= 2 and tokens[1] == "remote":
            if len(tokens) >= 3 and tokens[2] in ("add", "remove", "rm", "rename", "set-url", "prune"):
                return True, RiskLevel.DANGEROUS, f"Mutating git remote subcommand '{tokens[2]}' is dangerous."

    # 5. Check Allowlist (longest prefix match first, word-boundary safe)
    sorted_prefixes = sorted(ALLOWLIST.keys(), key=len, reverse=True)
    for prefix in sorted_prefixes:
        if _has_word_boundary_prefix(cmd_lower, prefix):
            risk = ALLOWLIST[prefix]
            return True, risk, f"Matched allowlist prefix '{prefix}' ({risk.name})."

    # 6. Default for unknown commands
    logger.info(f"[Terminal] Unknown command '{command}', defaulting to {DEFAULT_UNKNOWN_RISK.name}")
    return True, DEFAULT_UNKNOWN_RISK, "Command not in allowlist, assuming dangerous."
