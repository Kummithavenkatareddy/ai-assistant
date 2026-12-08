# Capability Registration & Bootstrap Boundaries Report (`9R-C8`)

**Phase:** `9R-C8`
**Authoritative Composition Boundaries:**
- [`contracts/capability.py`](file:///c:/Users/kvred/projects/ai-assistant/contracts/capability.py) (105 lines) — Runtime-neutral capability contracts
- [`capabilities/registry.py`](file:///c:/Users/kvred/projects/ai-assistant/capabilities/registry.py) (294 lines) — Application capability registry
- [`bootstrap/capabilities.py`](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/capabilities.py) (243 lines) — Sole concrete wiring authority
- [`bootstrap/composition.py`](file:///c:/Users/kvred/projects/ai-assistant/bootstrap/composition.py) (360 lines) — Root composition wiring `bootstrap.capabilities`

---

## 1. Decoupling `contracts/`, `execution/`, and `capabilities/`

Prior to Phase `9R-C8`, neutral execution registries (`execution/tools/registry.py`, `execution/verification/registry.py`, and `execution/tools/builtins.py`) imported concrete adapters, drivers, and verifiers directly, creating bidirectional coupling between framework infrastructure and concrete application domains.

Phase `9R-C8` separated concerns cleanly:

1. **Neutral Contracts (`contracts/capability.py`):**
   Extracted `ApplicationRegistrationType`, `CapabilityActionSpec`, `ApplicationCapability`, `POSITIVE_KEYWORDS`, `NEGATIVE_KEYWORDS`, `CONFIRMATION_POSITIVE_TOKENS`, `CONFIRMATION_NEGATIVE_TOKENS`, and `CONFIRMATION_TOKENS`. Zero imports from `capabilities/`, `execution/`, `interaction/`, or `services/`.
2. **Framework Registries (`execution/`):**
   - [`execution/tools/registry.py`](file:///c:/Users/kvred/projects/ai-assistant/execution/tools/registry.py) exposes `register_tool_registry_factory()` without statically importing any concrete tool adapters.
   - [`execution/verification/registry.py`](file:///c:/Users/kvred/projects/ai-assistant/execution/verification/registry.py) exposes `register_builtin_verifier_loader()` without statically importing any concrete domain verifiers.
   - `execution/verification/__init__.py` and `execution/adapters/__init__.py` use lazy `__getattr__` lookups so importing framework packages never triggers heavy driver loads.
3. **Bootstrap Registration Hub (`bootstrap/capabilities.py`):**
   - `create_default_tool_registry(*, wire_global_defaults=True)` instantiates and registers all **29** canonical `BaseTool` implementations across all 9 domains. Exposes `_LAZY_TOOL_EXPORTS` via module `__getattr__` for `execution/tools/builtins.py` shim backward compatibility without import-time coupling.
   - `register_builtin_capabilities(cap_registry=None)` registers all 9 `ApplicationCapability` contracts (`spotify`, `whatsapp`, `chrome`, `terminal`, `filesystem`, `desktop`, `vscode`, `antigravity`, `weather`).
   - `register_builtin_verifiers(verif_registry=None)` registers `FilesystemVerifier`, `SpotifyVerifier`, `WhatsAppVerifier`, `BrowserVerifier`, `DesktopVerifier`, and `TerminalVerifier` (including `"files"` prefix alias coverage discovered and verified during `9R-C8`) and binds the browser speech provider callback cleanly.

---

## 2. Boundary Verification & Extensibility

- **No Duplicate Registrations:** `DuplicateToolError` enforced on duplicate tool registration.
- **Extension Without Core Edits:** `test_custom_capability_extension_without_core_edits` verifies that registering a brand-new `BaseTool` + `ApplicationCapability` + `BaseVerifier` into `ToolRegistry`, `CapabilityRegistry`, and `VerificationRegistry` executes end-to-end through `ToolCallingLayer` with zero modifications to `execution/`, `orchestration/`, or `bootstrap/`.
- **AST Dependency Direction Check:** `test_dependency_direction_phase9r_c8_boundaries` verifies that `contracts/`, `security/`, `persistence/`, `events/`, `execution/tools/registry.py`, and `execution/verification/registry.py` have zero forbidden concrete imports into `capabilities/`.
