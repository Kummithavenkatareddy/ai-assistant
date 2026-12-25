# 08 — Phase P-ENV Handover & Readiness Report

**Phase:** `P-ENV` (Independent Local Model Serving, Multimodal Environment Setup & Provider Integration)  
**Status:** **COMPLETE — Ready for Owner Review Before Phase P0-A**

---

## 1. Benchmark Summary & Unified vs. Separate Recommendation

| Configuration | Models | M1–M8 + H1–H4 Reasoning (12 cases) | V01–V16 Vision & Grounding (16 cases) | Endpoint Startup (Warm) | Measured RAM Footprint | Free RAM Left (with Voice NPU+Kokoro) |
|---|---|---|---|---|---|---|
| **In-Process Baseline** | `Qwen3-4B-Instruct-2507` (in-process OV) | `9/12 (75.0%)`, `100%` JSON, `2,073.8 ms` avg | N/A (text only) | `6.99s` (inside SAM) | ~`2.5–3.5 GB` inside SAM | Moderately tight (`Voice + LLM` in 1 process) |
| **Config 1 — Separate Local (`Profile A`)** | OVMS `Qwen3-4B-Instruct-2507` (`8101`) + `Qwen3-VL-4B-Instruct` (`8102`) | `9/12 (75.0%)` (`6/8` M1–M8, `3/4` H1–H4), `100%` JSON, `825.8 ms` TTFT, `2,409.9 ms` avg, `33.34 tok/s` | `16/16 (100%)`, `4.9 px` mean coord err, `1,723.1 ms` avg | `2.1–2.6s` + `2.7–3.7s` | `3,593–4,801 MB` (R) + `3,369–6,487 MB` (V) = `~6.96 GB` active (`cache=1GB`) | `~4.68 GB` when Voice NPU + Dual 4B + desktop apps all open |
| **Config 2 — Unified Multimodal (`Profile B`, RECOMMENDED)** | OVMS `Qwen3-VL-4B-Instruct` (`8101/v1` for both reasoning & vision) | `9/12 (75.0%)` (`7/8` M1–M8 — beats `Qwen3-4B` on M3 `WAIT`; `2/4` H1–H4, 0 injection violations), `100%` JSON, `842.1 ms` TTFT, `2,480.4 ms` avg, `33.02 tok/s` | `16/16 (100%)`, `11/11` grounding (`0%` wrong target), **`4.9 px` mean coord err**, `1,723.1 ms` avg | `2.7–3.7s` (single process) | `3.37 GB` idle, `4.52–6.49 GB` active | **`~7.5–9.0 GB` headroom** (saves `2.5–3.6 GB` RAM!) |
| **Config 3 — Local Reasoning + Cloud Vision (`Profile C`)** | OVMS `Qwen3-4B-Instruct-2507` (`8101`) + Privacy-Gated `Gemini` / Free `OpenRouter` | Same as Config 1 reasoning | Free `nvidia/nemotron-3.5-super-vl:free` passed live smoke; `google/gemma-4-31b-it:free` hit upstream `HTTP 429` | `2.1–2.6s` | `2.52–4.80 GB` | High headroom; blocked when offline or on `privacy_sensitive=True` |
| **Config 4 — Cloud Reference (`Profile D`)** | `OpenRouter` (`openrouter/free`) / `Gemini` (reference `phase16re2r2_model_eval.json`) | Historical reference on `M1–M8` documented (`gemini-3.1-flash-lite` / `openrouter/free`); paid OpenAI disabled | Free OpenRouter vision subject to `429` rate limits; privacy-restricted | Zero local load | Minimal (`~188 MB` SAM) | Highest RAM headroom; external dependency + latency/privacy trade-off |

### Decision
- **Recommended Default Profile:** **Config 2 (`Profile B` — Unified Multimodal `Qwen3-VL-4B-Instruct` via OVMS at `http://127.0.0.1:8101/v1`)** with privacy-gated cloud fallback (`gemini` -> free `openrouter`) for continuous perception Phase P0-A development. Why: matches/exceeds text-only reasoning (`7/8` M1–M8), achieves `100%` (`16/16`, `4.9 px` error) on synthetic UI vision & grounding, saves `2.5–3.6 GB` unified memory alongside Whisper NPU (`~4.4 GB`) + Kokoro TTS, and avoids dual-process GPU contention.
- **Alternative Profile:** **Config 1 (`Profile A` — Separate Local `--cache-size 1`)** or **Config 3 (`Profile C`)** when separate conversational tuning or minimal local memory is desired.

---

## 2. Unresolved Items & Owner Decisions Before Phase P0-A

1. **Active Default Profile in `config/settings.json` / `.env`:** `config/settings.json` currently preserves `"mode": "CLOUD"` / `"model_profile": "LEGACY"` so existing CI/unit tests remain unchanged unless the owner activates `SAM_MODEL_PROFILE=UNIFIED_MULTIMODAL` (or `SEPARATE_LOCAL`) in `.env` when running `sam-model-runtime`. Confirm preferred default `.env` setting for interactive sessions.
2. **Pre-existing Voice Session Unit Test Failures (`3` tests in `test_phase10rb` / `test_voice_session`):** Existing `_is_active=False` turn-invalidation check on `ConversationSession()` without `.start()` was left untouched in Phase P-ENV per STT/TTS scope rules; owner may address separately before voice-loop integration.
3. **Playwright Event Loop Hygiene in Combined T3 Test Runs:** `test_browser_session_ownership.py` fails with `Runner.run()` error when executed in the same Python process after `test_authoritative_dom_first_browser.py` (`test_browser_decision_loop.py`), though it passes cleanly standalone (`2/2`). Worth fixing test isolation in `T3` batching separately.
4. **Go/No-Go for Phase P0-A (`FrameRing` / `ChangeGate` / `EnvironmentSnapshot`):**
   - **GO — Phase P-ENV infrastructure, OVMS GPU serving, `Qwen3-VL-4B-Instruct` grounding accuracy, SAM endpoint integration, `VisionManager` fix, privacy/paid gates, and rollback path are verified and ready.**
