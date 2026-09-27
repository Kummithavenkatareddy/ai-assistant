# Phase E1 — Target Layered Architecture Scaffolding

## 1. Overview & Scope

Phase E1 establishes the clean package directory scaffolding for the target layered architecture of Sam (Windows desktop voice AI assistant), as defined in the Phase E Migration Map.

**CRITICAL INVARIANT:**
Phase E1 is strictly structural scaffolding.
- **NO implementations were migrated** during this phase.
- **NO existing production files were moved, renamed, rewritten, or deleted.**
- **NO legacy workflows, capabilities, automation drivers, or registries were modified.**
- **NO duplicate contracts or placeholder classes were created.**
- **All target `__init__.py` files are intentionally minimal and side-effect-free.**

---

## 2. Target Directory Structure

The following top-level layers and domain subpackages have been scaffolded:

```
ai-assistant/
│
├── orchestration/                    # Authority layer: global routing, dispatch, task lifecycle, outcome evaluation
│   └── __init__.py
│
├── task_context/                     # Context management: execution state, entity resolution, working state
│   └── __init__.py
│
├── workflows/                        # High-level declarative multi-step business workflows
│   ├── __init__.py
│   ├── base/                         # Base workflow state machines, schemas, outcomes
│   │   └── __init__.py
│   ├── spotify/                      # Spotify-specific workflow sequences
│   │   └── __init__.py
│   ├── whatsapp/                     # WhatsApp-specific workflow sequences
│   │   └── __init__.py
│   ├── browser/                      # Web navigation / search workflow sequences
│   │   └── __init__.py
│   └── cross_app/                    # Multi-application coordinated workflows
│       └── __init__.py
│
├── capabilities/                     # Logical business capabilities exposed to agents & orchestrator
│   ├── __init__.py
│   ├── spotify/                      # High-level Spotify operations
│   │   └── __init__.py
│   ├── whatsapp/                     # High-level WhatsApp messaging & contact operations
│   │   └── __init__.py
│   └── browser/                      # High-level Browser searching & page operations
│       └── __init__.py
│
├── execution/                        # Concrete execution substrates, drivers, tools, and verification
│   ├── __init__.py
│   ├── tools/                        # Standardized tool execution wrappers
│   │   └── __init__.py
│   ├── adapters/                     # Execution adapters adapting legacy substrates to standard interfaces
│   │   └── __init__.py
│   ├── drivers/                      # Low-level OS, protocol, and application drivers
│   │   ├── __init__.py
│   │   ├── desktop/                  # UIA, Win32, PyAutoGUI, keyboard/mouse drivers
│   │   │   └── __init__.py
│   │   ├── spotify/                  # Web API & Desktop GUI drivers for Spotify
│   │   │   └── __init__.py
│   │   ├── whatsapp/                 # WhatsApp Web (Playwright/Chrome) & Desktop UIA drivers
│   │   │   └── __init__.py
│   │   └── browser/                  # Playwright / Chrome CDP browser drivers
│   │       └── __init__.py
│   └── verification/                 # Execution verification, visual/state outcome checkers
│       └── __init__.py
│
├── pipelines/                        # Input, voice, and streaming pipelines
│   └── __init__.py
│
├── providers/                        # External model/AI providers (Gemini, Local LLM, OpenRouter)
│   └── __init__.py
│
├── contracts/                        # Universal shared canonical data contracts & interfaces
│   └── __init__.py
│
└── infrastructure/                   # Core logging, database connections, configuration, event buses
    └── __init__.py
```

---

## 3. Purpose of Each Layer

1. **`orchestration/`**:
   The highest level of operational control. Houses the single authority for global routing (`DIRECT` vs `PLANNED`), task ownership, lifecycle management, cancellation, interruption, resumption, and final outcome evaluation.

2. **`task_context/`**:
   Holds the runtime task state, active execution context, semantic task variables, and resolved entities throughout a command's execution.

3. **`workflows/`**:
   Contains multi-step state machines and LangGraph engines. Workflows orchestrate capabilities to achieve complex goals, structured into `base/`, domain sub-workflows (`spotify/`, `whatsapp/`, `browser/`), and `cross_app/`.

4. **`capabilities/`**:
   Exposes high-level business capabilities to the orchestrator and agents. A capability hides driver implementation details and presents semantic actions (e.g. `play_track`, `send_message`, `search_web`).

5. **`execution/`**:
   Houses the concrete machinery:
   - `tools/`: Atomic tools exposed to LLMs.
   - `adapters/`: Bridging layers between heterogeneous systems.
   - `drivers/`: Raw interaction mechanisms (Desktop UIA, Spotify Web API, WhatsApp Playwright, Browser CDP).
   - `verification/`: Post-action state verification ensuring real-world outcomes match expectations.

6. **`pipelines/`**:
   Handles input transformation, audio capture, STT streaming, wake-word gating, and continuous voice loops.

7. **`providers/`**:
   Encapsulates model providers (Google Gemini Live, OpenAI-compatible endpoints, local models), providing fallback cascades and quota protection.

8. **`contracts/`**:
   Root for cross-cutting canonical contracts (`ActionResult`, `ExecutionStatus`, `ExecutionIdentity`, `ToolSchema`, etc.) when migrated safely in later subphases.

9. **`infrastructure/`**:
   Underlying system primitives: SQLite persistence, configuration managers, thread pools, and file stores.

---

## 4. Preserved Authority Invariants

All core decision and scheduling authorities remain strictly in their established locations:

- **Global Decision & Routing Authority:**
  [`core/orchestrator.py`](file:///C:/Users/kvred/projects/ai-assistant/core/orchestrator.py) is the sole authority for global routing, direct execution, planning delegation, task ownership, cancellation, and final workflow outcome evaluation.
- **Scheduling Authority:**
  [`core/task_scheduler.py`](file:///C:/Users/kvred/projects/ai-assistant/core/task_scheduler.py) is the sole authority for task scheduling, queue management, and resource concurrency locks.
- **Subordinate Agents & Engines:**
  [`core/executive_agent.py`](file:///C:/Users/kvred/projects/ai-assistant/core/executive_agent.py), [`core/harness/harness.py`](file:///C:/Users/kvred/projects/ai-assistant/core/harness/harness.py), and `core/workflow_state_machine.py` remain subordinate execution components.
- **Canonical Contracts:**
  - `ActionResult`, `ExecutionStatus`, `VerificationStatus` reside canonically in [`core/results/action_result.py`](file:///C:/Users/kvred/projects/ai-assistant/core/results/action_result.py).
  - `ExecutionIdentity` resides canonically in [`core/session/identifiers.py`](file:///C:/Users/kvred/projects/ai-assistant/core/session/identifiers.py).
  - `BaseTool`, `ToolSchema`, and `ToolRegistry` reside canonically in `tools/contracts/`.
  - `CapabilityRegistry` resides canonically in [`core/capability_registry.py`](file:///C:/Users/kvred/projects/ai-assistant/core/capability_registry.py).

---

## 5. Strangler Migration & Compatibility Strategy

Phase E follows the **Strangler Fig Application Pattern**:
1. **Parallel Existence**: The new package hierarchy exists side-by-side with existing directories (`core/`, `services/`, `automation/`, `tools/`, `memory/`).
2. **Side-Effect-Free Scaffolding**: Target `__init__.py` files contain only docstrings and `__all__ = []`. They do not eagerly import modules, start daemons, initialize hardware, or open network/database connections.
3. **Zero Early Shims**: No compatibility shims were added in E1 because no files were moved. Compatibility shims will only be introduced when a canonical implementation is physically relocated in subsequent subphases (E2, E3, etc.).
4. **Zero Production Regressions**: Legacy code paths and existing test suites (Phases A, B, C, D) remain 100% green and completely unmodified.
