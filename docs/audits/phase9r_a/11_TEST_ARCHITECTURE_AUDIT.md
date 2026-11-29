# SAM — Phase 9R-A Test Architecture Audit
## Audit Date: 2026-11-25

---

## 1. Test Suite Overview

| Metric | Value |
|---|---|
| Total test files | ~171 |
| Test directories | 24 sub-directories under `tests/` |
| Historical passing tests (Phase 9D baseline) | 494 |
| Historical frontend tests | 55 |
| Known barge-in test failures | 7 |

---

## 2. Test Organization by Directory

| Directory | Category | Subsystem Covered | Files |
|---|---|---|---|
| `tests/architecture/` | Integration | Agent harness, routing, task control, browser, memory | 23 |
| `tests/capabilities/` | Integration | CapabilityRegistry | 1 |
| `tests/contracts/` | Contract | BaseTool, ActionResult, task state, agent contracts | 7 |
| `tests/core/` | Unit/Integration | Orchestrator, scheduler, session, routing, barge-in | 15 |
| `tests/database/` | Integration | Database isolation | 1 |
| `tests/e2e/` | E2E | Full system, desktop native, agent activity | 3 |
| `tests/execution/` | Integration | Browser execution, decision loop, session ownership | many |
| `tests/hardening/` | Security/Integration | WhatsApp confirmation, task recovery, recipient resolver | 4 |
| `tests/memory/` | Unit/Integration | Memory service, retrieval, embeddings, vector store | 8 |
| `tests/orchestration/` | Integration | Clarification, latency, routing, phase-c orchestration | 6 |
| `tests/packaging/` | Integration | Production packaging | 1 |
| `tests/pipelines/` | Integration | Unified input pipeline | 1 |
| `tests/planning/` | Unit | Planner reliability, boundary enforcement, PydanticAI planner | 3 |
| `tests/providers/` | Integration | LLM gateway, OpenWakeWord | 3 |
| `tests/routing/` | Unit/Integration | MainAgent intent, voice/text parity, task control | 5 |
| `tests/runtime/` | Integration | E2E scenarios, startup, server fresh start | 5 |
| `tests/security/` | Security | Approvals, fail-closed, trust, filesystem, sandbox | 10 |
| `tests/server/` | Integration | FastAPI, WebSocket, audio ingress, endpoints | 6 |
| `tests/services/` | Integration | Audio hardware, voice session, STT, vision | 8 |
| `tests/stt/` | Integration | OpenVINO STT, cache | 3 |
| `tests/whatsapp/` | Integration | WhatsApp desktop fixes | 1 |
| `tests/workflows/` | Integration | Browser, Spotify, WhatsApp workflows | 10 |

---

## 3. Key Test Files

### Security Tests (Critical Coverage)

| Test File | Coverage | Quality |
|---|---|---|
| `tests/security/test_human_in_the_loop_approvals.py` | Full approval lifecycle | HIGH |
| `tests/security/test_phase9b_fail_closed_execution.py` | Fail-closed execution | HIGH |
| `tests/security/test_phase9b_input_trust_and_privacy.py` | Input trust, metadata stripping | HIGH |
| `tests/security/test_phase9c_security_verification.py` | Phase 9C security | HIGH |
| `tests/security/test_sandbox_and_filesystem.py` | Filesystem sandboxing | HIGH |
| `tests/security/test_trusted_approvals_slice1.py` | Approval Slice 1 | HIGH |
| `tests/security/test_trusted_approvals_slice2.py` | Approval Slice 2 | HIGH |
| `tests/security/test_trusted_approvals_subphase_b.py` | Approval Phase B | HIGH |

### Architecture Tests (Structural Coverage)

| Test File | Coverage |
|---|---|
| `tests/architecture/test_architecture_rules.py` | Architecture boundary rules |
| `tests/architecture/test_unified_execution_authority.py` | Single execution authority |
| `tests/architecture/test_executive_agent_boundary.py` | ExecutiveAgent boundary |
| `tests/architecture/test_canonical_task_state.py` | TaskStateStore invariants |

### Barge-In Tests (7 Known Failures)

**Location**: `tests/core/test_phase3_barge_in.py`

The 7 historical barge-in test failures were reported in Phase 9D. These tests cover the interruption of active TTS speech by a new wake word detection. The failures are likely:
- **Timing-sensitive** race conditions between TTS interruption and wake word detection
- **Hardware-dependent** — require real audio hardware
- **Thread-ordering** dependencies in the voice loop

**Classification**: 
- 3-4 likely ENVIRONMENT_FAILURE (hardware-dependent)
- 2-3 likely TEST_ISOLATION_DEFECT (timing races)
- Behavioral requirement: **STILL VALID** — barge-in is a core user experience feature

---

## 4. Test Quality Issues

### Tests with Legacy Implementation References

| Test | Legacy Reference | Still Valid? |
|---|---|---|
| `tests/core/test_task_scheduler.py` | `core/task_scheduler.py` (legacy) | PARTIALLY — test behavioral requirements still valid |
| `tests/architecture/test_executive_agent_boundary.py` | `core/executive_agent.py` (legacy) | REVIEW — boundary rules still valid |
| `tests/core/test_deterministic_routing.py` | Routing logic | LIKELY VALID |

### Missing Coverage Areas

| Area | Coverage Status | Risk |
|---|---|---|
| `core/orchestrator.py` recovery logic | PARTIAL | HIGH — crash recovery is critical |
| `core/scheduler/scheduler.py` concurrency | PARTIAL | HIGH |
| `services/assistant_manager.py` voice loop | MINIMAL | MEDIUM |
| `frontend/` audio pipeline | Tests exist in `tests/services/test_frontend_audio_architecture.py` | MEDIUM |
| `core/executive_agent.py` isolation | TEST EXISTS but references legacy | LOW (if deletable) |

### Tests Using Real Hardware

| Test | Hardware | Can Run in CI? |
|---|---|---|
| `tests/providers/test_openwakeword_stabilization.py` | Microphone + OpenWakeWord | NO |
| `tests/services/test_audio_hardware_ownership.py` | Audio hardware | NO |
| `tools/test_voice_hardware_smoke.py` | Full audio stack | NO |
| Barge-in tests | Real TTS + mic | NO |

### Tests Using Real External Services

| Test | External Service | Risk |
|---|---|---|
| `tests/providers/test_llm_gateway.py` | LLM API (Google/Gemini) | Requires API key |
| `tests/providers/test_llm_gateway_failover.py` | Multiple LLM providers | Requires API keys |

---

## 5. Test Isolation Assessment

| Test Category | DB Isolation | Mock Coverage | Assessment |
|---|---|---|---|
| Security tests | `:memory:` SQLite | YES (approval/attempt mocks) | GOOD |
| Contract tests | In-memory | Full mocks | GOOD |
| Architecture tests | Mixed | Partial mocks | MEDIUM |
| E2E tests | Real database | Minimal mocks | LOW — potential for state pollution |
| Workflow tests | Real database | Minimal mocks | LOW |

---

## 6. Architecture Enforcement Tests

The following test files enforce architectural invariants:

| Test | Rule Enforced |
|---|---|
| `tests/architecture/test_architecture_rules.py` | Layer dependency rules |
| `tests/architecture/test_unified_execution_authority.py` | Single orchestrator rule |
| `tests/contracts/test_agent_contracts.py` | Agent interface contracts |
| `tests/contracts/test_tool_contracts.py` | BaseTool template method |
| `tests/core/test_task_state_store_ownership.py` | Exclusive TaskStateStore writes |

These architecture tests are valuable and should be expanded to enforce:
- No production imports of legacy orchestrator
- No direct adapter invocation bypassing ToolCallingLayer
- Contract dependency neutrality
- Single scheduler construction

---

## 7. Frontend Tests

| Test File | Coverage |
|---|---|
| `frontend/src/components/visual/__tests__/ParticleBackground.test.tsx` | Visual component |
| `frontend/src/services/audio/__tests__/AudioInputManager.test.ts` | Audio input service |
| Vitest configuration | Frontend test runner |

55 historical frontend tests reported passing. These cover audio services, components, and integration.
