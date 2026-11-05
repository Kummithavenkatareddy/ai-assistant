# SAM — System Architecture & Component Responsibilities

**Project:** SAM — A Modular Agentic Framework for OS-Level Task Automation  
**Repository:** `C:\Users\kvred\projects\ai-assistant`  
**Date:** 2026-11-05  

---

## 1. High-Level Architecture Overview

SAM is structured into clean, unidirectional layers with strict boundary enforcement:

```
┌────────────────────────────────────────────────────────┐
│               Presentation Layer (UI)                  │
│       PySide6 MainWindow | Terminal UI | Widgets       │
└───────────────────────────┬────────────────────────────┘
                            │
┌───────────────────────────▼────────────────────────────┐
│              Service & Ingestion Layer                 │
│ AssistantManager | AudioInputRuntime | STT/TTS Runtime │
└───────────────────────────┬────────────────────────────┘
                            │
┌───────────────────────────▼────────────────────────────┐
│             Decision & Arbitration Layer               │
│   ConversationTaskRouter (L0/L1/L2) | ConversationMgr  │
└─────────────┬────────────────────────────┬─────────────┘
              │ (CHAT: Direct Response)    │ (ACTION: Task)
              ▼                            ▼
   Immediate Voice / Text        ┌───────────────────────┐
   Response & Log                │   Planning Layer      │
                                 │   TaskGraphPlanner    │
                                 └───────────┬───────────┘
                                             │
┌────────────────────────────────────────────▼───────────┐
│              Orchestration & Scheduling                │
│    Coordinator | DeterministicScheduler | AgentPool   │
└───────────────────────────┬────────────────────────────┘
                            │
┌───────────────────────────▼────────────────────────────┐
│             Execution Harness & Security               │
│   AgentHarness | ApprovalManager | CapabilitySigner    │
└───────────────────────────┬────────────────────────────┘
                            │
┌───────────────────────────▼────────────────────────────┐
│               Tool Boundary & Adapters                 │
│  BaseTool Template Method | ToolCallingLayer | Adapters│
└────────────────────────────────────────────────────────┘
```

---

## 2. Invariants & Responsibilities

### 2.1 Separation of Chat and Task Planning
- **Invariant:** Ordinary conversational questions never enter the task planning, tool execution, or scheduling pipelines.
- **Implementation:** `ConversationTaskRouter` / `ConversationManager` immediately handles `CHAT` queries, returning spoken and text responses without scheduling overhead.

### 2.2 Sole Hardware Owners
- **Audio Input:** `services.audio.audio_input_runtime.AudioInputRuntime` is the sole owner of the microphone. Lock acquisition is managed via `AudioLockManager`.
- **Desktop Focus:** Desktop input (mouse/keyboard) is serialized via `ResourceManager`'s exclusive `desktop_input` lock.

### 2.3 Three Logical Roles
- **Planner (`IPlanner`):** Formulates discrete, dependency-aware `TaskGraph` DAGs. Strictly read-only; never invokes tools or alters system state.
- **Executor (`IExecutionAgent`):** Derives parameters and drives execution through `ToolCallingLayer` / `AgentHarness`. Respects permissions and deadlines.
- **Verifier (`IVerifier`):** Validates postconditions against execution outcomes. Triages failures into `TRANSIENT` (retry with backoff), `STRUCTURAL` (replan graph), or `FATAL` (abort). Never mutates application state.

### 2.4 Filesystem Sandboxing & Subprocess Management
- **Path Sanitization:** Centralized `PathSanitizer` enforces canonical path resolution within approved root directories, strictly blocks directory traversal attacks (`../`), null-byte injections, and protects sensitive operating system directories (`PROTECTED_SYSTEM_PATHS`).
- **Child Process Termination:** Terminal execution driver manages OS-level process trees with `kill_process_tree` (`taskkill /F /T /PID` on Windows with `stdin=subprocess.DEVNULL` and `proc.kill()`), tied to `CancellationToken` for deterministic cancellation and timeout handling.

### 2.5 Declarative Skills & Policy Engine
- **Declarative Schemas:** Capabilities and authorization policies are defined via `SkillDefinition` and `PolicyRule` schemas.
- **Skill Registry:** `SkillRegistry` manages dynamic registration and enablement lifecycles for built-in and user-extended skills.
- **Policy Engine:** `PolicyEngine` evaluates tool operations against priority-ordered rules and conditions prior to execution, providing a clean separation between capability declaration, authorization policy, and execution logic.

