# Phase 9R-C3 BaseTool Split Report

**Phase:** 9R-C3
**Date:** 2026-11-26
**Work Package:** WP3

---

## 1. Motivation

Prior to 9R-C3, `contracts/tool.py` contained `BaseTool` with 5 lazy security imports inside `BaseTool.execute()`:

```python
from security.approval_manager import SecurityViolationError, canonicalize_arguments, compute_payload_sha256
from security.capability import MissingExecutionCapabilityError, get_capability_signer
```

This violated the architecture invariant that `contracts/` must be runtime-neutral. Any module importing from `contracts.tool.BaseTool` transitively pulled in `security.*` at runtime.

---

## 2. Split Design

### `contracts/tool.py` — Pure ToolContract

```python
class ToolContract(ABC):
    """Runtime-neutral abstract tool contract. Zero security imports."""

    @abstractmethod
    def execute(
        self,
        parameters: Dict[str, Any],
        cancellation_token: Optional[CancellationTokenProtocol] = None,
        task_context: Optional[TaskContextProtocol] = None,
    ) -> Any: ...

    def verify(self, result: Any, task_context: Optional[TaskContextProtocol] = None) -> bool:
        """Default no-op verification. Override for read-only result verification."""
        return True

BaseToolContract = ToolContract  # backward-compat alias
```

**Imports:** Only `abc`, `typing`, `contracts.protocols`. Zero `security`, `execution`, `core`, or `services` imports.

### `execution/tools/base.py` — Concrete Enforcement BaseTool

```python
class BaseTool(ToolContract):
    """Concrete enforcement subclass. Security imports at module level."""

    # Module-level security imports (no longer lazy):
    from security.approval_manager import ApprovalManager, SecurityViolationError, ...
    from security.capability import CapabilitySigner, ...

    def execute(self, parameters, cancellation_token=None, task_context=None) -> ActionResult:
        # 1. Capability verification
        # 2. Confirmation gating (HITL)
        # 3. Resource reservation
        # 4. _do_execute() delegation
        # 5. Resource consumption

    def _do_execute(self, parameters, ...) -> ActionResult:
        raise NotImplementedError("New tools must implement _do_execute")
```

---

## 3. Import Site Migration

### Production Adapters (13 sites)

| File | Old Import | New Import |
|------|-----------|-----------|
| `execution/adapters/antigravity.py` | `from contracts.tool import BaseTool` | `from execution.tools.base import BaseTool` |
| `execution/adapters/browser.py` | `from contracts.tool import BaseTool` | `from execution.tools.base import BaseTool` |
| `execution/adapters/desktop.py` | `from contracts.tool import BaseTool` | `from execution.tools.base import BaseTool` |
| `execution/adapters/files.py` | `from contracts.tool import BaseTool` | `from execution.tools.base import BaseTool` |
| `execution/adapters/spotify.py` | `from contracts.tool import BaseTool` | `from execution.tools.base import BaseTool` |
| `execution/adapters/terminal.py` | `from contracts.tool import BaseTool` | `from execution.tools.base import BaseTool` |
| `execution/adapters/vscode.py` | `from contracts.tool import BaseTool` | `from execution.tools.base import BaseTool` |
| `execution/adapters/weather.py` | `from contracts.tool import BaseTool` | `from execution.tools.base import BaseTool` |
| `execution/adapters/whatsapp.py` | `from contracts.tool import BaseTool` | `from execution.tools.base import BaseTool` |
| `execution/agents/execution_agent.py` | `from contracts.tool import BaseTool` | `from execution.tools.base import BaseTool` |
| `execution/tools/calling_layer.py` | `from contracts.tool import BaseTool` | `from execution.tools.base import BaseTool` |
| `execution/tools/registry.py` | `from contracts.tool import BaseTool` | `from execution.tools.base import BaseTool` |

### Test Files (21 sites)

All test files in `tests/architecture/`, `tests/contracts/`, `tests/execution/`, `tests/hardening/`, `tests/planning/`, `tests/security/` updated (`22` test import sites total, including `tests/hardening/test_phase9r_c2r_hardening.py`). `tests/contracts/test_tool_contracts.py` additionally imports `ToolContract, BaseToolContract` from `contracts.tool`.

To prevent a circular import between `execution/adapters/* -> execution/tools/base` (which initializes `execution/tools/__init__.py`) and `execution/tools/builtins -> execution/adapters/*`, `execution/tools/__init__.py` now exposes `create_default_tool_registry` and `build_default_registry` lazily via PEP 562 `__getattr__`.

---

## 4. Verification

| Check | Result |
|-------|--------|
| `contracts/tool.py` has no security/execution imports (AST) | ✅ Verified by `test_contracts_tool_has_no_security_or_execution_imports` |
| `execution/tools/base.py` imports from security.* | ✅ Verified by `test_execution_tools_base_imports_security` |
| `issubclass(BaseTool, ToolContract)` | ✅ True — verified by `test_basetool_is_subclass_of_toolcontract` |
| 21 legacy `execute` overrides still in `REVIEWED_BASETOOL_EXECUTE_ALLOWLIST` | ✅ Unchanged — targeted for 9R-C5 |

---

## 5. Backward Compatibility

- `BaseToolContract = ToolContract` alias preserves any code importing `BaseToolContract`.
- `BaseTool(ToolContract)` preserves `isinstance(tool, ToolContract)` checks in `ToolCallingLayer`.
- `contracts/__init__.py` now exports `ToolContract` and `BaseToolContract` (not `BaseTool` — moved to `execution.tools.base`).
