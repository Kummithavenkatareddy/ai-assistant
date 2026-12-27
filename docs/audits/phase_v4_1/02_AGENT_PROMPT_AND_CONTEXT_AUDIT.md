# Phase V4.1 — 02. Agent Prompt and Context Audit

| Agent | Prompt Source | Version / Status | Context Injected | Output Contract | Pre-V4.1 Defect Found | Fix Applied |
|---|---|---|---|---|---|---|
| **MainAgent** (`agents/main_agent.py`) | `MAIN_AGENT_SYSTEM_PROMPT` + Layer 1.5 compact JSON prompt | Upgraded **`1.0.0` → `1.1.0`** | `MainAgentContext` (`user_text`, last 3 turns, active tasks, recent artifacts, pending interaction) | `IntentDecisionContract` | Did NOT distinguish live local-evidence questions from general `CHAT`; Layer 1.5 returned `CLARIFICATION_REQUIRED` for WhatsApp read | Added `_LIVE_LOCAL_EVIDENCE_TASK_PATTERNS` before `_INFORMATIONAL_CHAT_PATTERNS`; updated both `MAIN_AGENT_SYSTEM_PROMPT` and Layer 1.5 prompt |
| **PlannerAgent** (`agents/planner_agent.py`) | `PLANNER_SYSTEM_INSTRUCTION` + dynamic `@agent.system_prompt` | Present & intact | `PlannerContext` (`task_id`, `goal`, pruned `tool_catalogue`, `capability_catalogue`, completed steps, constraints) | `PlanProposalContract` (`extra="forbid"`) | `ToolRegistry.select_relevant_tools()` pruned V4 tools; `planner.py:FAST_ACTION_PATTERNS` bypassed launch prerequisite for Spotify and lacked Terminal/WhatsApp-read plans | Updated `select_relevant_tools()` synonyms & `ALIAS_MAP`; added deterministic multi-step project discovery→Git inspect and Spotify open→play plans |
| **ExecutionAgent** (`agents/execution_agent.py`) | `EXECUTOR_SYSTEM_PROMPT` | Present & intact | `ExecutorContext` (`assigned_step`, `registered_tools`, `prerequisite_outputs`, `verified_observations`, deadline) | `ToolSelectionProposal` (`is_authorization=False`) | Dependent step output (`selected.path`) needed verifier support; `spotify.play` failed if Spotify wasn't open yet | `SpotifyPlayTool._do_execute()` launches & verifies Spotify readiness when hwnd missing; `ProjectContextCache` forwards verified repo path cleanly |
| **VerifierAgent** (`agents/verifier_agent.py`) | `VERIFIER_SYSTEM_PROMPT` | Present & intact | Empirical `ActionResult`, observation records, expected postconditions | `LLMVerificationAssessment` / deterministic `BaseVerifier` | `files.discover_project`, `spotify.shortcut`, `whatsapp.read_messages` were missing from `bootstrap/capabilities.py` verifier registration; `FilesystemVerifier` lacked `discover_project` branch | Registered all 4 verifier keys in `bootstrap/capabilities.py` and added explicit `discover_project` `.git` verification in `FilesystemVerifier` |

## Preserved Architectural Invariants

- All four agents remain isolated under `agents/` with single `AppRuntime`.
- `MainAgent` has zero execution authority (`is_authorization=False`).
- `PlannerAgent` never executes tools; strictly validates DAG & tool-registry membership.
- `ExecutionAgent` dispatches solely through `ToolCallingLayer` with recursive forbidden-flag rejection.
- `VerifierAgent` is strictly read-only (`Execution success != verification success`).
