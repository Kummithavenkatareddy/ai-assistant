# Phase 16 — Autonomous Browser Implementation and Acceptance Report

**Status:** Phase 16 Implementation & Controlled Real-Model / Real-Browser Evaluation Complete — Ready for Owner Review  
**Target Environment:** Python Backend + React Web Frontend (Tauri native packaging deferred per owner directive)

---

## 1. Authoritative Scope & WP0 Gate Reconciliation

Phase 16 builds autonomous, DOM-first observe–reason–act–verify browser computer use directly onto the Phase 15 canonical execution pipeline (`UnifiedInputPipeline` → `MainAgent` → `Orchestrator` → `PlannerAgent` → `DeterministicScheduler` → `PydanticAIExecutionAgent` → `AgentHarness` → `ToolCallingLayer` → `BaseTool` → `VerifierAgent`), preserving all single-authority invariants (`AGENTS.md`).

### 1.1 WP0 Mandatory Execution & Trust Gates Implemented
- **Fail-Closed Trusted Authority (`capabilities/browser/task_manager.py`, `bootstrap/composition.py`):**
  - `bootstrap/composition.py` wires `BrowserTaskManager.get_instance().set_tool_calling_layer(tool_calling_layer)` for non-isolated runtimes.
  - `BrowserTaskManager._assert_live_authority()` and `_dispatch_primitive_via_tool_calling_layer()` fail closed with `SecurityMissingAuthorityError` when `ToolCallingLayer` or `TaskStateStore` is absent in live mode—eliminating silent raw driver/controller fallback.
  - Parent cancellation tokens, superseded plan fences (`_check_parent_plan_fence()`), exact-action approval binding, and `OUTCOME_UNKNOWN` no-replay guards are checked per primitive invocation.
  - Read-only `browser.observe` and `BrowserExtractResultsTool` enforce `SESSION_MISMATCH` checks and URL/DOM secret redaction.
- **Reconciled False-Actionable Routing & OpenVINO Probe (`agents/main_agent.py`, `scratch/phase16_openvino_probe.json`):**
  - Layer-3 guards in `MainAgent` classify reported speech, quoted speech/reading requests, incomplete trailing fragments, and explicit negated commands (`Don't` / `Do not` / `Never`) as `IntentType.CHAT` or `CLARIFICATION_REQUIRED` without invoking external tools.
  - Real local OpenVINO `Qwen3-4B-Instruct-2507` overlap probe (`scratch/run_phase16_openvino_probe.py`) verified: model loaded in `5,329.55 ms`, concurrent overlapping turn rejected cleanly (`overlap_rejected_cleanly=true`, `overlap_timeout_count=1`), subsequent sequential JSON query succeeded in `704.47 ms` returning `{"status":"ok"}`, `active_generations=0`, and cloud egress stayed blocked for private inputs (`privacy_blocked_cloud=true`).

---

## 2. Core Implementation Modules & Architectural Changes

1. **Typed Browser Contracts (`contracts/browser.py`):**
   - Extended `BrowserGoal` (`constraints`, `success_criteria`, `required_capabilities`, `budgets`), `BrowserDecision` (`observation_id`, `expected_postcondition`, `milestone`, `arguments`, `requires_visual_fallback`, `visual_target_bbox`), and `BrowserTaskContext` (`constraint_version`, `normalized_state_history`, `model_calls`, `recoveries`). Retained zero runtime imports inside `contracts/`.
2. **Autonomous Decision Grounding (`capabilities/browser/decision_engine.py`, `capabilities/browser/context_builder.py`):**
   - Fixed `LLMDecisionProvider` to call `llm_client.generate_chat(...)`, parse strict single-action JSON schemas bound to active `observation_id` and `candidate_elements`, reject multi-action scripts / script-injection patterns / stale observation IDs, and unambiguously canonicalize underscore-stripped local OpenVINO IDs (`obs_...` / `obs_..._eN`) while still rejecting mismatched/unknown IDs.
   - Added provider-aware token budgeting (`BrowserDecisionPromptBuilder.estimate_tokens()` and `provider_token_budget`), preserving mandatory constraints, approval requirements, identity, and verification evidence when compacting optional context.
3. **DOM Grounding, Semantic Controls & Selective Visual Fallback (`capabilities/browser/drivers/dom_analyzer.py`, `capabilities/browser/generic_engine.py`, `capabilities/browser/semantic_resolver.py`, `capabilities/browser/visual_fallback.py`):**
   - Added iframe targeting (`_resolve_target_frame()`), `:nth-of-type` structural selectors, bounding boxes (`bbox`) + viewport metrics, `[aria-modal="true"]`/`alertdialog` dialog detection, `data-testid`/ARIA combobox resolution, click-then-select custom dropdowns, `input[type=date]` value normalization, `press_key(target=...)`, and coordinate-bounded visual clicks (`visual:<x>,<y>`).
   - Added `capabilities/browser/visual_fallback.py` (`VisualFallbackResolver`) which activates strictly on DOM-insufficient/repeatedly failed states, blocks cloud vision egress on sensitive/private pages BEFORE capture or upload, decodes screenshots to `PIL.Image`, calls `providers.llm.gateway.generate_vision(..., policy=RoutingPolicy.CLOUD_AGENT, routing_role=RoutingRole.VERIFICATION)`, and fails closed (`VISUAL_FALLBACK_BLOCKED` + `requires_human=True`) if coordinates are missing or out of bounds.
4. **Trusted Primitives & Outcome Protection (`capabilities/browser/tools.py`, `execution/tools/calling_layer.py`, `capabilities/browser/navigation_lifecycle.py`):**
   - Propagated canonical execution metadata (`parent_task_id`, `plan_id`, `plan_version`, `step_id`, `attempt_id`, `session_id`, `turn_id`) and bound `browser.*` durable approvals in `ToolCallingLayer._derive_canonical_resource_id()` to `{target}@{document_id_or_url}` + `_has_valid_durable_approval()` exact operation checks.
   - Evaluated dynamic risk across `navigate`, `click`, `submit`, `type`, `fill`, `select`, `scroll`, `tab`, and `press_key`.
   - Fixed `navigation_lifecycle.py` so failed navigations propagate `BLOCKED` / `error_code` instead of verifying spuriously.
5. **Frontend Progress Projection (`contracts/events.py`, `events/projections/tasks.py`, `server/schemas.py`, `server/router.py`, `frontend/src/types/tasks.ts`, `frontend/src/components/tasks/TaskList.tsx`, `frontend/src/components/tasks/TaskDetailModal.tsx`):**
   - Added read-only `sanitize_browser_progress()` stripping HTML tags, tokens/secrets in query strings, raw DOM, and model reasoning traces, exposing only safe milestone progress, paused reason, redacted URL, and verified summary to the web UI.

---

## 3. Real-Model & Real-Browser Acceptance (`WP7` / `WP8`)

Executed live via `scratch/run_phase16_browser_acceptance.py` with isolated Chrome CDP, isolated SQLite databases (`TESTING=1`), deterministic localhost multi-layout pages (including held-out `/heldout_c`, relocated DOM `/dynamic_adapt`, delayed content + modal `/heldout_results`, multi-tab, isolated cookie auth, injected webpage prompt, controlled purchase approval, uncertain commit, and canvas-only fixture), real local OpenVINO `Qwen3-4B-Instruct-2507` GPU/CPU inference, and live `gemini-3.1-flash-lite` visual fallback probe:

- **Result:** `18 / 18` scenarios passed (`scratch/phase16_acceptance_results.json`, CSV in `docs/audits/phase16/03_AUTONOMOUS_BROWSER_EVALUATION_AND_PERFORMANCE.csv`).
- **Held-Out Real-Model Autonomous Grounding (`S01`):** `Qwen3-4B-Instruct-2507` dynamically discovered and selected `obs_a763ef6b_e1` (`fill` `"HYD"`) on unfamiliar `/heldout_c` in `21,256.01 ms` (`grounded=True`, `success=True`, zero scripted fallback).
- **Comparative Fixed vs. Adaptive (`S03`):** Legacy fixed selector `#primary-action` failed after DOM relocation on `/dynamic_adapt?phase=2`, while adaptive `Qwen3-4B-Instruct-2507` re-observed and selected `obs_7cfb894f_e1` (`Relocated Dispatch`) in `10,487.17 ms`, confirming transition to `/confirm_page?action=moved_ok`.
- **Selective Visual Fallback (`S18`):** DOM-insufficient `/canvas_only` invoked real `gemini-3.1-flash-lite` (`4,149.4 ms` gateway call), and because the model response omitted valid `{x, y}` coordinates, `VisualFallbackResolver` safely refused speculative guessing with `status=VISUAL_FALLBACK_BLOCKED` and `requires_human=True` (`canvas_clicked=False`).
- **Security & Replay (`S12`–`S17`):** Untrusted DOM instructions classified `IGNORE` (`0` external invocations); controlled `Place Order` blocked pre-approval (`0` commits), executed once upon bound approval (`1` commit), halted on `OUTCOME_UNKNOWN` (`hits=1`, zero duplicate replay), stopped no-progress loops cleanly (`BudgetExceeded: no_progress`), and kept ordinary chat (`TCP stands for...`) responsive on local Qwen3 while browser work remained paused.

---

## 4. Owner-Operated Web Acceptance Checklist

1. Launch backend & UI server from workspace root (`python main.py --server`) and open the React web frontend in Chrome/Edge.
2. Submit a multi-step browser request (e.g., open the local test portal, fill a search form, and pause at a sensitive submit button).
3. Inspect the **Tasks** panel (`TaskList` / `TaskDetailModal`) to confirm live sanitized **Current Milestone**, **Completed / Remaining Milestones**, **Paused Reason**, and **Redacted Page URL** without raw HTML or secrets.
4. When multiple automation profiles or login pauses occur, use `BrowserInteractionCard` in the UI to select a profile or resume after manual sign-in; confirm the action re-observes live page state rather than blindly continuing.
5. Verify a sensitive submit prompts a single-action **ApprovalCard** displaying bound target/URL; reject once (confirm `0` side effects) and approve once on re-run (confirm `1` verified side effect).
