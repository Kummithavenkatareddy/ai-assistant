# Phase V4.3 — Effective Agent Prompts & Tool Schemas

**Status:** Grounding hardened and verified via unit tests; live OVMS payload inspection pending (OVMS `8101` stopped during this turn).

---

## 1. PlannerAgent Grounding Fix ([planner_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/planner_agent.py))

- Previously, `PlannerAgent.plan()` relied on `select_relevant_tools(context.goal)` alone without falling back if the pruned result was empty and did not log the final `(tools=N, capabilities=M)` counts entering `self.agent.run(...)`.
- Updated `plan()`:
  - Checks `if self.tool_registry and not context.tool_catalogue:` (covers both `None` and `[]`!).
  - Falls back to `self.expand_tool_catalogue()` if `build_tool_catalogue(goal=context.goal)` returns empty.
  - Populates `context.capability_catalogue = self.build_capability_catalogue()` whenever empty.
  - Logs `[PlannerAgent] Planning goal for task '...': '...' (tools=<N>, capabilities=<M>)`.
- Retains full parameter schemas (`type`, `required`, `enum_values`, `default`), `permission_level`, `idempotency_mode`, and `required_resources` from the authoritative runtime `ToolRegistry` (zero duplicate registries).
- Verified by `test_planner_agent_expands_empty_pruned_catalogue` (**PASSED**).

## 2. Role-Specific Instruction Boundaries Preserved

| Agent | Role Contract | Tool/Authority Boundary |
| --- | --- | --- |
| `MainAgent` | Intent classification (CHAT vs ACTIONABLE_TASK vs CLARIFICATION_REQUIRED); preserves app/entity context | Never executes tools or fakes status |
| `PlannerAgent` | Produces `PlanProposalContract` from supplied `ToolRegistry` catalogue including prerequisites & dependencies | Never executes tools or invents tool names (DAG + registry validated) |
| `ExecutionAgent` | Executes only validated & authorized steps via `AgentHarness` / `ToolCallingLayer` | Never invents evidence or bypasses approval mismatch |
| `VerifierAgent` | Compares observed evidence against step postconditions and goal expectations | Read-only verification only |

## 3. Effective Serialization Note

- V4.1 previously verified `providers/llm/pydantic_ai_adapter.py` sends `roles=['system', 'user']` and `response_format={'type': 'json_object'}` to `http://127.0.0.1:8101/v1/chat/completions`.
- Deterministic fast-path plans (e.g., `play naatu naatu`, `send message to ...`, `open spotify`) now carry explicit tool-level retry caps (`max_retries=0` honored in `DeterministicScheduler`) and honest goal-aware `PARTIALLY_COMPLETED` summaries.
