# Phase P1-D2 — Baseline and Change Inventory

**Repository:** `c:\Users\kvred\projects\ai-assistant`  
**Branch / Commit:** `automation/browser` @ `fc3ad1916176f6bbadcd81349e77446cf91909e0`  
**Working Tree:** `86` pre-existing uncommitted entries at P1-D2 entry (zero destructive Git operations; zero auto-commits or pushes; sensitive `.env` excluded).  
**Runtime:** Python `3.14.3` | Playwright `1.62.0` (pinned `playwright==1.62.0` in `requirements.txt`) | Independent OVMS Profile B (`Qwen3-VL-4B-Instruct` INT4, GPU, `http://127.0.0.1:8101/v1`).

## 1. Phase-Grouped Inventory of the 86 Uncommitted Entries

| Phase Group | Count | Representative Paths |
|---|---:|---|
| **P-ENV / P0-A (Model Serving & Provider Integration)** | 12 | `.env.example`, `config/settings.json`, `config/settings.py`, `providers/llm/{adapters,gateway,local_conversation_provider,local_provider,openrouter_provider}.py`, `tests/providers/{test_llm_gateway_failover,test_phase_p_env_integration}.py`, `docs/audits/phase_p_env/`, `docs/audits/phase_p0a/` |
| **P0-B (Continuous Local Perception)** | 10 | `contracts/perception.py`, `perception/`, `core/desktop_context_manager.py`, `core/vision_manager.py`, `events/telemetry.py`, `bootstrap/{composition,lifecycle}.py`, `tests/perception/`, `docs/audits/phase_p0b/` |
| **P0-C (Input Arbitration & Safety)** | 13 | `contracts/safety.py`, `execution/native_input.py`, `security/{input_arbiter,safety_controller,approval_manager}.py`, `capabilities/desktop/{keyboard,mouse}.py`, `orchestration/{orchestrator,scheduling/scheduler}.py`, `server/{router,schemas}.py`, `tests/safety/`, `docs/audits/phase_p0c/` |
| **P1-A (Native Playwright ARIA & Snapshot Registry)** | 7 | `capabilities/browser/drivers/playwright_aria_adapter.py`, `capabilities/browser/drivers/{controller,dom_analyzer,deduplication,interaction_manager,navigation_manager}.py`, `tests/execution/test_p1a_native_aria_adapter.py`, `docs/audits/phase_p1a/` |
| **P1-B (Dynamic UI Tracker & Lifecycles)** | 6 | `capabilities/browser/dynamic_ui_tracker.py`, `capabilities/browser/{context_builder,recovery,validator,verification}.py`, `tests/execution/test_p1b_dynamic_ui.py`, `docs/audits/phase_p1b/` |
| **P1-C / P1-D0 / P1-D1 (Selective Visual Grounding & Hardening)** | 10 | `contracts/browser.py`, `capabilities/browser/{visual_fallback,generic_engine,decision_engine,task_manager,tools}.py`, `requirements.txt`, `tests/execution/{test_p1c_visual_grounding,test_p1d_grounding_hardening}.py`, `docs/audits/{phase_p1c,phase_p1d}/` |
| **Pre-Existing Cross-Cutting / Voice / UI / Docs** | 28 | `agents/main_agent.py`, `capabilities/{spotify,whatsapp}/`, `core/system_events/event_types.py`, `execution/harness.py`, `execution/tools/{base,calling_layer}.py`, `frontend/src/{App.tsx,components/common/Header.tsx,services/api.ts}`, `interaction/voice/session.py`, `scripts/select_tests.py`, `tests/{architecture,core,execution,services}/`, `docs/audits/continuous_perception_study/`, `docs/software_engineering_analysis/` |

*Note:* Entries added in P1-D2 itself: `tests/execution/test_p1d2_overlay_and_auth.py` and `docs/audits/phase_p1d2/`.

## 2. Reproducible Checkpoint Proposal (Owner Review Only — Not Executed)

1. Verify `.env`, `database/`, `agent/`, and `scratch/` remain gitignored.
2. Stage & commit in logical phase batches (`chore(p0-env)`, `feat(p0-b-perception)`, `feat(p0-c-safety)`, `feat(p1-browser)`), running `scripts/select_tests.py --changed --tier T3` before tagging a clean baseline checkpoint prior to P2.
