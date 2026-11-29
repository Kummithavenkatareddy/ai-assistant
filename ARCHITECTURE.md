# SAM — System Architecture & Component Responsibilities

> [!NOTE]
> Authoritative current architecture documentation now lives in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [AGENTS.md](AGENTS.md) (Phase `9R-C9` consolidation).

**Project:** SAM — A Modular Agentic Framework for OS-Level Task Automation

**Canonical Execution Flow:** `UnifiedInputPipeline` -> `MainAgent` -> `Orchestrator` -> `PlannerAgent` -> `TaskStateStore` -> `DeterministicScheduler` -> `PydanticAIExecutionAgent` -> `AgentHarness` -> `ToolCallingLayer` -> `BaseTool.execute` -> `_do_execute` -> `VerifierAgent`.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the complete module table, UI/Tauri boundaries, and security invariants.

