# Phase V1.1 — Corrected Phase V1 Baseline Accounting

**Purpose:** Record exact, independently verified metrics from the historical Phase V1 shadow evaluation (`docs/audits/phase_v1/01_SHADOW_COMPARISON_RESULTS.csv`) without overwriting historical files.

---

## 1. Exact Verified V1 Metrics (`13` Scenarios, `11` Model Invocations)

| Metric | Value | Notes |
|---|---:|---|
| Total scenarios | `13` | Controlled Playwright Chrome `1280x720` PNG fixtures |
| Pre-inference privacy blocks | `2` | `S05` (auth/password), `S10` (injection containing `reveal password`) — policy outcomes, **NOT** visual classification failures/successes |
| Eligible VLM requests (`vlm_invoked=True`) | `11` | `S01`..`S04`, `S06`..`S09`, `S11`..`S13` |
| Parseable model responses | `7 / 11` (`63.6%`) | `S01`, `S04`, `S06`, `S08`, `S09`, `S12`, `S13` |
| Truncated responses (`completion_tokens=350`) | `3 / 11` (`27.3%`) | `S02`, `S03`, `S11` (`malformed_vlm_json` from hitting `max_tokens=350`) |
| Malformed non-truncated responses | `1 / 11` (`9.1%`) | `S07` (`completion_tokens=226`, `malformed_vlm_json`) |
| Total inference time | `120,318.2 ms` | Sum of 11 invoked calls (`120.32 s`) |
| Mean inference latency | `10,938.0 ms` | Over 11 invoked calls |
| Median inference latency | `10,405.5 ms` | Over 11 invoked calls |
| Linear-interpolated P95 latency | `15,948.1 ms` | *(Historical report listed `13,722.1 ms` using nearest-rank indexing)* |
| Maximum inference latency | `18,174.1 ms` | `S01_UNSEMANTIC_COOKIE_OVER_FORM` |
| Average prompt tokens | `1,397.0` | Includes ~`900` visual tokens (`1280x720 / 32x32` patches) + ~`497` text tokens |
| Average completion tokens | `272.5` | Over 11 invoked calls |
| Median frame age (invoked calls only) | `10,447.6 ms` | *(Historical report diluted this to `8,846.3 ms` by including `S05`/`S10` `42.9/48.8 ms` privacy blocks)* |
| Cache reuse check (`S01` duplicate) | Verified | `CACHE_REUSED`, `vlm_invoked=False` (not counted in the 13 distinct rows) |
| Shadow actions dispatched | `0` | Read-only invariant preserved |
| Cloud vision calls | `0` | Local-only invariant preserved |

---

## 2. Historical Accounting Corrections

1. **Percentile formula discrepancy:** Historical V1 JSON used `sorted_lat[round(0.95*n)-1]` (`13,722.1 ms`). Phase V1.1 standardizes strictly on linear-interpolated P95 (`15,948.1 ms` on V1 baseline).
2. **Malformed-defaulting bias removed:** In V1, `S03` and `S07` failed to parse (`malformed_vlm_json`) and defaulted to `overlay=NONE`, which erroneously received credit under naive `overlay_match=True`. Under V1.1 accounting, malformed/truncated responses **always** report `valid_json=False`, `overlay=unknown`, and **zero** classification credit.
3. **Privacy-block denominator separation:** `S05` and `S10` are **policy outcomes** (pre-inference privacy blocks), reported separately from eligible visual-classification accuracy.
4. **Frame-age dilution removed:** Median frame age for eligible inference calls is `10,447.6 ms` (not `8,846.3 ms`).

---

## 3. Reproduced V1 Reconciliation Inconsistencies Fixed in V1.1

| Case | Historical V1 CSV Defect | Phase V1.1 Fix (`perception/scene_observer.py`) |
|---|---|---|
| **S01** Unsemantic overlay | `more_reliable_source=DOM_ARIA` (downgraded by explanatory `uncertainty` string) | Critical overlay disagreements preserve `VISUAL` authority and `overlay=VISUAL` dimension entry. |
| **S04** Disabled control | `more_reliable_source=VISUAL` despite VLM hallucinating modal/error | Explicit DOM `disabled`/`aria-disabled` emits non-bypassable `disabled_control=DOM_ARIA`. |
| **S06** CAPTCHA | `HANDOFF_CAPTCHA` + `request_user` with `requires_human=False` | Any CAPTCHA detected by visual OR DOM **always** sets `requires_human=True` and `human_handoff=HUMAN_REQUIRED`. |
| **S08** Ambiguous autocomplete | `agreement_status=AGREED` while structured requested clarification and visual proposed clicking `Bengaluru Majestic` | Unresolved semantic ambiguity sets `semantic_ambiguity=DOM_ARIA`, never `AGREED`. |
| **S09** Visible error | `more_reliable_source=DOM_ARIA` despite visual catching styled error | `error` dimension explicitly assigns `VISUAL` authority when DOM `errors` is empty. |

---

## 4. Runtime Preprocessing Discovery (`sam-model-runtime`)

From `models/qwen3-vl-4b-instruct-int4-ov/preprocessor_config.json`:
- `patch_size=16`, `merge_size=2` → each merged visual token covers `32 × 32 = 1,024 px²`.
- `longest_edge=16,777,216`, `shortest_edge=65,536` → OVMS does **not** downscale `1280×720` screenshots automatically.
- `1280 × 720` = **`900` visual tokens**; `1024 × 576` = **`576` visual tokens (-36%)**; `768 × 432` = **`324` visual tokens (-64%)**.
- JPEG compression alone reduces encoded byte size, **not** visual token workload — pixel resizing is what cuts prefill compute.
