# Phase 9R-B — Dependency & Architecture Rules Specification (`09_DEPENDENCY_AND_ARCHITECTURE_RULES.md`)

**Purpose:** Define machine-enforceable static AST & structural guardrails for Phase `9R-C` and `9R-D` (expanding [`tests/architecture/test_architecture_rules.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py)).

---

## 1. Authoritative Dependency Matrix (`importer -> imported_module`)

**Allowed Top-Level Import Direction Table (`✓` Permitted, `✗` Banned):**

| Importer \ Imported | `config` | `contracts` | `events` | `persistence` | `providers` | `memory` | `security` | `capabilities` | `execution` | `agents` | `orchestration` | `interaction` | `server` | `bootstrap` |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **`contracts`** | ✗ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| **`config`** | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| **`events`** | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| **`persistence`** | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| **`providers`** | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| **`memory`** | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ | ✗ |
| **`security`** | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✓ | **✗** | **✗** | ✗ | ✗ | ✗ | ✗ | ✗ |
| **`capabilities`** | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ |
| **`execution`** | ✓ | ✓ | ✓ | ✗ | ✓ | ✗ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ | ✗ |
| **`agents`** | ✓ | ✓ | ✓ | ✗ | ✓ | ✓ | ✗ | ✗ | ✓ | ✓ | ✗ | ✗ | ✗ | ✗ |
| **`orchestration`** | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✓ | ✓ | ✓\* | ✗ | ✗ |
| **`interaction`** | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✗ | ✗ | ✗ | ✓\* | ✓ | ✗ | ✗ |
| **`server`** | ✓ | ✓ | ✓ | ✓ | ✗ | ✓ | ✓ | **✗** | **✗** | ✗ | ✓ | ✓ | ✓ | ✗ |
| **`bootstrap`** | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |

*\*Note:* Mutual runtime interaction between `orchestration` (task lifecycle) and `interaction` (pending slot ownership) should narrow toward explicit `contracts` / `events` ports in `9R-C2` so `orchestration` only depends downward on `interaction` or shared `contracts/`.

---

## 2. Banned Packages & Forbidden Cross-Layer Edges

1. **Banned Legacy Package Roots (`DELETED_LEGACY_PACKAGES` expansion):**
   - Existing: `"actions", "brain", "ai", "assistant", "task_context", "browser", "whatsapp", "vision", "wakeword", "voice_runtime", "speech"` *(NOTE: remove `"agents"` from this banned list in `9R-C2` when `execution/agents/` promotes to root `agents/`)*.
   - Additions post `9R-C6`: `"core"` (retired), `"services"` (retired), `"pipelines"` (retired), `"infrastructure"` (retired), `"workflows"` (if absorbed).
   - Banned Legacy Modules (exact module paths): `executive_agent`, `task_scheduler`, `fast_router`, `intent_router`, `llm_router`, `multi_level_decision_router`, `action_executor`, `sam_harness` / `core.harness.harness`, `langgraph_workflow`, `core.coordinator`.
2. **Forbidden Cross-Layer Imports:**
   - `contracts -> *` (any runtime layer, including dynamic in-function imports of `security/` once `contracts/tool.py` splits).
   - `security -> capabilities | execution | agents | orchestration | server` (fixes `security/permission_manager.py:200` UIA driver import).
   - `capabilities/*/driver -> interaction | orchestration | server | agents` (fixes `execution/drivers/desktop/vision.py:103` mutating `ConversationManager` directly).
   - `server -> capabilities | execution | providers` (fixes `server/router.py:31` importing `FileReadTool` directly).
   - `memory -> orchestration | execution | capabilities | server`.
   - `providers -> orchestration | interaction | agents | capabilities | execution | server`.
   - Raw `sqlite3.connect("database/...")` outside `persistence/` (prevents DB path bypasses across test/runtime environments).

---

## 3. Concrete AST Guardrail Rules (Python Specs for `9R-D`)

The following AST validation checks are designed for [`tests/architecture/test_architecture_rules.py`](file:///c:/Users/kvred/projects/ai-assistant/tests/architecture/test_architecture_rules.py):

```python
# 1. Whole-AST (not just tree.body!) layer dependency enforcement — catches lazy inner imports too!
def _extract_all_imports(py_path: Path) -> list[tuple[int, str]]:
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    # Skip `if TYPE_CHECKING:` blocks cleanly while scanning all runtime function/method bodies
    ...

# Rule A: Contracts must have zero imports (top-level OR lazy runtime) from any runtime package
# Rule B: Security must never import execution, capabilities, agents, orchestration, or server
# Rule C: Server must never import execution.adapters, capabilities, or execution.drivers
# Rule D: Drivers (capabilities/*/driver/) must never import interaction, services, core.conversation_manager, or assistant_manager
# Rule E: Raw sqlite3.connect(...) forbidden in production packages except persistence/database.py (and explicit test helpers)
# Rule F: All BaseTool subclasses must reside under execution/ or capabilities/ and must NOT override `execute()`
#         (only `_do_execute()`), preserving fail-closed ExecutionCapability enforcement.
# Rule G: VerifierAgent & capability verifiers must never import state-mutating adapters cleanly or invoke DANGEROUS tools.
```

---

## 4. Security & Persistence Non-Negotiable Invariants
1. **Fail-Closed `BaseTool.execute`:** Every tool subclass implements `_do_execute()` only; `execute()` enforces `ExecutionCapability` verification (`ApprovalManager` + `CapabilitySigner`) for all `DANGEROUS` tools and operations.
2. **Read-Only Verifier Isolation:** Any call from `VerifierAgent` targeting a non-`READ_ONLY` tool is rejected by `ToolCallingLayer` with `VERIFIER_MUTATION_FORBIDDEN`.
3. **Hermetic Database Paths:** Production code never constructs relative `"database/memory.db"` or `"database/sam.db"` paths outside `persistence/database.py`. Every environment variable override (`SAM_DATABASE_PATH`, `SAM_DATA_DIR`) applies uniformly to tasks, approvals, memory, and contacts.
4. **No Tracked Runtime Profiles or Debug Media:** Pre-commit / CI hygiene rule checks `git ls-files` contains `0` entries under `scratch/chrome_profile/`, `database/`, `agent/`, or root `debug_*.wav`.
