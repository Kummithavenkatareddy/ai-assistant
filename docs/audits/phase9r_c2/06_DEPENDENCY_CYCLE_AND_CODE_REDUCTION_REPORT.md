# SAM Phase 9R-C2 — Dependency Cycle & Code Reduction Report

## 1. Phase Progression Metrics (Measured via AST Scanner)

| Metric | Wave `9R-C2.0` Baseline | Post-Wave `9R-C2.1` | Post-Wave `9R-C2.2` | Post-Wave `9R-C2.3` (Final) | Delta (`9R-C2.0` -> `9R-C2.3`) |
|---|---:|---:|---:|---:|---:|
| Inventoried Python Modules (`_iter_first_party_non_test_py`) | 457 | 450 | 438 | **419** | **-38 modules** (-8.3%) |
| Internal First-Party Import Edges | 1,694 | — | — | **1,391** | **-303 edges** (-17.9%) |
| Reviewed Legacy AST Hits (`LEGACY_HITS`) | 80 | 67 | 37 | **0** | **-80 hits** (-100%) |
| `BaseTool.execute` Overrides (`BASETOOL_EXEC_OVERRIDES`) | 26 | 26 | 22 | **21** | **-5 overrides** (-19.2%) |
| Strongly Connected Components (`SCCS`) | 3 | 3 | 3 | **3** | 0 (no new cycles) |
| Giant Cycle SCC Module Count | 118 | 114 | 110 | **105** | **-13 modules** (-11.0%) |

## 2. Code Deletion & Extraction Volume

- **Deleted Production Files (`23`):** `12,006` LOC removed (`2,354` Wave 1 + `2,421` Wave 2 + `7,231` Wave 3).
- **Deleted Legacy Scripts (`15`):** `2,624` LOC removed.
- **Deleted Obsolete Tests (`2`):** `614` LOC removed.
- **Combined Deleted File Volume:** `40` files / `15,244` LOC removed, plus `519` LOC stripped via dormant `Orchestrator.process_turn()` removal and additional legacy bridge removals across active modules (`128 files changed, 3091 insertions(+), 20186 deletions(-)` overall working tree `git diff --shortstat` across Phase `9R-C0`/`C1`/`C2` unstaged work).

## 3. Remaining Non-Zero Cycles (Preserved Baseline for `9R-C4`–`9R-C8`)

All 3 remaining SCCs are enforced by `test_dependency_cycle_scc_baseline_does_not_grow()` with updated ceilings (`total_edges <= 1391`, `len(sccs) <= 3`, `max(len) <= 105`):
1. `SCC(2)`: `execution.drivers.spotify.controller` <-> `execution.drivers.spotify.shortcuts`
2. `SCC(2)`: `execution.drivers.whatsapp.driver` <-> `execution.verification.whatsapp`
3. `SCC(105)`: Core/execution/voice runtime cluster (reduced by 13 nodes via legacy authority removal; scheduled for staged package boundary breaking in `9R-C3`–`9R-C8`).

## 4. Packaging & Sidecar Verification

- `build_packaging/sam-backend.spec` & `build_sidecar.py`: Verified `providers.resource_manager.*` canonical hidden imports are present and **0** retired Phase `9R-C2` module references exist in packaging manifests.
- `frontend`: `npm test -- --run` (**55 passed** across 9 test files) and `npm run build` (`tsc && vite build`) succeeded cleanly.
