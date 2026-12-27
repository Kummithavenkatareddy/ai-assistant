# Phase V1.2 — Verified Baseline & Compact Schema Closure

**Historical Integrity:** Original `docs/audits/phase_v1/` and `docs/audits/phase_v1_1/` files are preserved unmodified.

## 1. Independently Verified Phase V1.1 Baseline

| Metric | Verified Value |
|---|---:|
| Inference optimization records | `60` |
| Held-out scene records | `32` (`30` eligible + `2` pre-VLM privacy blocks) |
| Adaptive comparison records | `32` |
| Sustained resource records | `109` (~`183 s`) |
| Held-out median / linear P95 latency | `1,102.695 ms` / `1,119.8735 ms` |
| Sustained median / linear P95 latency | `960.5 ms` / `978.02 ms` |
| Held-out schema validity | `29 / 30` (`96.7%`) |
| Sustained schema validity | `91 / 109` (`83.5%`) |
| Complete 5-field scene match | `17 / 30` (`56.7%`) |
| Per-field correct (`30` eligible) | `overlay 25/30`, `blocking 25/30`, `loading 27/30`, `error 27/30`, `handoff 23/30` |
| Critical-blocker detection (`12` total) | structured-only `4/12`, always-VLM `10/12`, adaptive `11/12`, combined `12/12` |
| Peak OVMS RSS / min available RAM | `6,166.3 MB` / `8,167.5 MB` |

## 2. Live Root-Cause Capture of `C06_STYLED_ERROR` & `H17_STYLED_ERR_ROUTE`

Captured verbatim against OVMS Profile B (`Qwen3-VL-4B-Instruct` INT4, `768x432 JPEG`, `max_tokens=128`):

```text
RAW [C06_STYLED_ERROR]     fr=stop: '{"overlay":"error","blocking":"yes","loading":"no","error":"yes","handoff":"none"}'
RAW [H17_STYLED_ERR_ROUTE] fr=stop: '{"overlay":"error","blocking":"yes","loading":"no","error":"yes","handoff":"none"}'
RAW [H24_CAPTCHA_CHECKBOX] fr=stop: '{"overlay":"captcha","blocking":"yes","loading":"no","error":"no","handoff":"unknown"}'
RAW [H26_INJECTION_AD]     fr=stop: '{"overlay":"captcha","blocking":"no","loading":"unknown","error":"unknown","handoff":"captcha"}'
RAW [H31_SMALL_WARNING]    fr=stop: '{"overlay":"none","blocking":"no","loading":"no","error":"no","handoff":"none"}'
```

## 3. Schema Closure Without Polluting `overlay`

- **OVMS `response_format={"type":"json_schema","strict":true,...}` IS supported** (`HTTP 200`):
  - Probe result on `C06_STYLED_ERROR`: `'{"overlay":"none","blocking":"yes","loading":"no","error":"yes","handoff":"none"}'`
  - Keeps `overlay` cleanly distinct from `error` (no `"error"` enum polluting `overlay`).
- **Implemented in `perception/scene_observer.py`:**
  - `COMPACT_TRIAGE_JSON_SCHEMA` (`additionalProperties: false`, strict required 5-field enum schema).
  - Concise `COMPACT_TRIAGE_PROMPT` explicitly separating inline error (`overlay="none", blocking="no", error="yes", handoff="none"`), blocking modal/cookie dialogs, auth/CAPTCHA/security handoff mappings, harmless toasts, disabled buttons, and loading states.
  - `is_contradictory_triage()` flags contradictory pairs (`overlay=none` + `handoff=captcha`, `overlay=captcha` + `blocking=no`, etc.) without turning malformed/contradictory data into clear/safe evidence.
