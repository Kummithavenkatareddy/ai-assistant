# Terminal Capability Isolation & Verification Report (`9R-C8`)

**Phase:** `9R-C8`
**Canonical Package:** `capabilities/terminal/` (**5** `.py` files)

---

## 1. Isolation From Generic Desktop Automation

Historically, `execution/drivers/desktop/terminal_actions.py` coupled shell command execution directly into the generic desktop driver hierarchy alongside GUI window/mouse/keyboard actions, while `execution/verification/desktop.py` handled terminal verification implicitly.

Phase `9R-C8` established `capabilities/terminal/` as a dedicated first-class capability domain:

- [`capabilities/terminal/__init__.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/terminal/__init__.py): Clean public package surface exporting `get_terminal_capability`, `evaluate_risk`, `execute_command`, `kill_process_tree`, `TerminalExecuteTool`, and `TerminalVerifier`.
- [`capabilities/terminal/capability.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/terminal/capability.py): Canonical `terminal` (`execute` -> `terminal.execute`) `ApplicationCapability` contract.
- [`capabilities/terminal/driver.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/terminal/driver.py): Isolated process execution & Windows/POSIX process-tree cleanup (`execute_command`, `kill_process_tree`).
- [`capabilities/terminal/tools.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/terminal/tools.py): Canonical `TerminalExecuteTool` (`terminal.execute`) inheriting `BaseTool._do_execute()`.
- [`capabilities/terminal/verification.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/terminal/verification.py): Dedicated `TerminalVerifier`.

Compatibility shims remain intact at `execution/adapters/terminal.py` (`-> capabilities.terminal.tools`) and `execution/drivers/desktop/terminal_actions.py` (`-> capabilities.terminal.driver`).

---

## 2. Preserved Security Policy Purity (`security/terminal_policy.py`)

- `capabilities/terminal/driver.py` consumes `evaluate_risk`, `ALLOWLIST`, `DEFAULT_UNKNOWN_RISK`, `DENYLIST`, `RiskLevel`, `SHELL_ESCAPE_PREFIXES`, and `_COMPOUND_OPERATORS` strictly from [`security/terminal_policy.py`](file:///c:/Users/kvred/projects/ai-assistant/security/terminal_policy.py).
- `security/terminal_policy.py` keeps zero imports from `capabilities/`, `execution/drivers/`, or `subprocess`, classifying dangerous commands (`rm -rf /tmp/nonexistent` -> `RiskLevel.DANGEROUS`, `allowed=False`) purely offline.

---

## 3. Fail-Closed `TerminalVerifier` Behavior

Verified in [`capabilities/terminal/verification.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/terminal/verification.py) and tested under `test_terminal_capability_isolated_and_verified_with_fake_runner`:

- Non-success `ActionResult` -> `verified=False`, `VerificationStatus.FAILED`.
- Explicit `exit_code == 0` / `returncode == 0` OR captured `command` + `stdout`/`output` -> `verified=True`, `VerificationStatus.VERIFIED`.
- Success `ActionResult` lacking exit code and captured output (`data={}`) -> fails closed with `verified=False`, `VerificationStatus.UNAVAILABLE` (instead of assuming process success).
