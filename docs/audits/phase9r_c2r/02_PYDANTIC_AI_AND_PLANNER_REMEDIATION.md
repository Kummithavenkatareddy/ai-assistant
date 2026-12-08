# SAM Phase 9R-C2R — PydanticAI & Planner Remediation Report

**Scope:** Work Packages `WP1` & `WP2`  
**Runtime Packages Verified:** `pydantic-ai-slim==2.66.0`, Python `3.14.3`

---

## 1. WP1 — PydanticAI `2.66.0` & `SamGatewayModel` Schema Compatibility

### Defects Identified in `9R-C2`
1. `execution/agents/execution_agent.py` constructed PydanticAI `Agent(...)` with deprecated/removed `result_type=ToolSelectionProposal` and read `.data` instead of `.output`, crashing under `pydantic-ai-slim==2.66.0`.
2. `providers/llm/pydantic_ai_adapter.py` (`SamGatewayModel`) forwarded system prompts without embedding PydanticAI's generated `output_tools[0].parameters_json_schema`, causing gateway/local models to return unparsed or schema-noncompliant payloads on retries.
3. Calling `agent.run_sync(...)` when an `asyncio` loop was already running raised event-loop reentrancy errors.
4. `StepExecutionReport.from_action_result` / `to_action_result` ([contracts/agents/execution.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/agents/execution.py)) and `PydanticAIExecutionAgent.execute_step` ([execution/agents/execution_agent.py](file:///c:/Users/kvred/projects/ai-assistant/execution/agents/execution_agent.py)) dropped `ActionResult.verified` (`False` on reconstruction) and placed success messages inside `error_message` on `SUCCEEDED` steps, causing `BrowserVerifier` (`url_evidence` + `verified`) and downstream verifiers to misclassify verified tool outputs as `FAILED`.

### Remediations Implemented
- **`providers/llm/pydantic_ai_adapter.py`:**
  - Added `_augment_system_with_output_schema()` injecting `"JSON Schema: ..."` from `model_request_parameters.output_tools[0].parameters_json_schema` into `combined_system` uniformly across both `model_manager.execute_request` and `providers.llm.gateway.generate_chat` code paths.
  - Added unified `_build_model_response()` helper eliminating duplicate response wrapping.
- **`execution/agents/execution_agent.py`:**
  - Migrated `Agent(...)` calls to `output_type=ToolSelectionProposal` and `.output`, removed dead empty `mock_inference` stub, added optional `model` kwarg on `PydanticAIExecutionAgent.__init__`, and added `asyncio.get_running_loop()` `ThreadPoolExecutor` fallback around `agent.run_sync(...)`.
  - Updated `execute_step` success report creation to carry `"tool_verified"` and `"tool_message"` inside `metadata`.
- **`contracts/agents/execution.py`:**
  - Updated `from_action_result` to set `error_message=None` when `outcome == ExecutionOutcome.SUCCEEDED` (preserving errors strictly on failure paths) and store `"tool_verified"` / `"tool_message"` in `metadata`.
  - Updated `to_action_result` to restore `verified=bool(self.metadata.get("tool_verified", False))` and tool message cleanly.

---

## 2. WP2 — Planner Contract, Query Preservation & Deterministic Routing

### Defects Identified in `9R-C2`
1. `PLANNER_SYSTEM_INSTRUCTION` in [execution/agents/planner_agent.py](file:///c:/Users/kvred/projects/ai-assistant/execution/agents/planner_agent.py) lacked explicit enumeration of `PlanProposalContract` and `StepPlanContract` field names, causing structured output validation retries.
2. [core/planner/planner.py](file:///c:/Users/kvred/projects/ai-assistant/core/planner/planner.py) retained stale `PLANNER_SYSTEM_PROMPT` / unused imports, stripped `"songs"` / `"music"` tokens prematurely in `"play dude songs"`, and contained an overly greedy `whatsapp.search_contact` regex (`^(?:find|search|lookup)\s+([A-Za-z0-9_\s]+)$`) that hijacked `"Search buses on abhibus from Nellore to Bangalore on 10 October 2026"` away from `browser.search_buses`.
3. [capabilities/browser/task_manager.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/task_manager.py) populated `url` and `title` only inside `BrowserTaskResult.data` rather than `BrowserTaskResult.url`/`title`, causing `BrowserBusSearchTool` -> `BrowserVerifier` URL evidence checks to evaluate `url=""`.

### Remediations Implemented
- **`execution/agents/planner_agent.py`:** Documented exact contract fields (`plan_id`, `task_id`, `goal`, `steps`, `step_id`, `tool_name`, `tool_args`, `dependencies`, `expected_postconditions`, `clarification_requirements`).
- **`core/planner/planner.py` & `core/planner/task_graph_planner.py`:** Fixed Spotify media query extraction so `"play dude songs"` / `"play coldplay songs"` preserve full query arguments; added `_extract_bus_search_args` + `browser.search_buses` deterministic pattern before WhatsApp contact lookup and restricted `whatsapp.search_contact` via negative lookahead excluding bus/ticket/media/web keywords.
- **`capabilities/browser/task_manager.py` & `execution/adapters/browser.py`:** Propagated `obs.url` / `obs.title` onto `BrowserTaskResult` and fell back to `task_res.data` in `BrowserBusSearchTool.execute`.
