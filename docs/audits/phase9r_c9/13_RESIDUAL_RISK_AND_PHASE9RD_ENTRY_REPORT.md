# Phase 9R-C9 — Residual Risk & Phase 9R-D Entry Readiness Report (`13`)

---

## 1. Remaining Residual Technical Risks & Environmental Blockers

1. **PyInstaller / Tauri Full Native Sidecar Build (`BLOCKED / NOT_RUN`):**
   - `PyInstaller` is absent in `.\agent\Scripts\python.exe`, preventing sidecar executable emission at `src-tauri/binaries/sam-backend/` and causing `src-tauri` `cargo check` (`tauri-build`) to exit `101` (`resource path binaries\sam-backend doesn't exist`).
   - Packaging spec `build_packaging/sam-backend.spec` (`CHECKED=251 MISSING=0`) and `build_packaging/build_sidecar.py` are updated and clean so Phase `9R-D` or release CI with PyInstaller installed can execute `build_sidecar.py` and `npx tauri build` directly.
2. **Git Working Tree Needs Controlled Authorization Before Commit:**
   - Branch `agents-hardening` contains accumulated Phase `9R-C0..C9` changes (`git status --short`: `612` paths — `261 M`, `208 D`, `143 ??`) with an empty staging index (`0` staged).
   - `models/resource_manager/` (physical source mirror) and `scratch/chrome_profile/` (`507` tracked files) remain untouched per Phase `9R-C9` preservation rules until explicit user Git cleanup authorization.
3. **Residual Internal SCCs (`max_scc = 45`):**
   - `contracts/`, `bootstrap/`, and `events/` are `100%` acyclic. Two larger domain clusters remain (`SCC(45)` interaction/orchestration/voice cluster and `SCC(29)` browser internal cluster), both tightly guarded by `test_architecture_rules.py` (`max_scc <= 46`).
4. **Live Hardware / GUI App / Network LLM Suites Excluded by Offline Gate:**
   - Tests marked `hardware`, `live_app`, `live_llm`, or `benchmark` did not execute under `TESTING=1`. Dedicated physical validation belongs to Phase `9R-D` / acceptance verification with live devices/apps attached.
5. **External `laya` Checkpoint RuntimeWarning:**
   - External checkpoint `convaiinnovations/laya` emits `RuntimeWarning` in `laya/agent.py:1668` on load; harmless to offline deterministic behavior and left unmodified in site-packages.

---

## 2. Phase `9R-D` Entry Readiness Checklist

| Readiness Criterion | Status | Evidence |
| :--- | :--- | :--- |
| Authoritative single-path backend runtime (`bootstrap/` -> `agents/` -> `orchestration/` -> `execution/` -> `capabilities/`) | **READY** | `ACCEPTANCE_9RC9: 20/20 PASSED`; clean snapshot `SNAPSHOT_BOOT_OK 29` |
| Compatibility shims & dormant `core.agent_pool` / `core.conversation_task_router` retired | **READY** | `0` unexpected Class A/C entries remaining (`154 RETIRED`); enforced by `test_architecture_rules.py` |
| Security & verification fixes (`TerminalVerifier`, `WhatsAppVerifier`, `ApprovalManager`, `EventBus`, `WS SYNC_REQUIRED`) | **READY** | `tests/security/test_phase9r_c9_followups.py` & `scripts/run_acceptance_9rc9.py` passed |
| Frontend Vitest + `tsc && vite build` | **READY** | `11` test files / `61` tests passed; Vite build succeeded (`1621 modules`) |
| Full PyInstaller + Tauri NSIS native package verification | **ENVIRONMENTALLY BLOCKED** | Install `PyInstaller` in release build environment before running `build_sidecar.py` |
