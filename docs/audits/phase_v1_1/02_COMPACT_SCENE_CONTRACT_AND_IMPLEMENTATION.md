# Phase V1.1 — Compact Scene Triage Contract & Implementation Summary

## 1. Compact Scene Triage Contract

Default mode in `VisualSceneObserver` is now `SceneTriageMode.COMPACT_TRIAGE`, strictly separated from:
- Target grounding (`capabilities/browser/visual_fallback.py`, P1-C/P1-D)
- Specific postcondition verification (`capabilities/browser/verification.py`, `BrowserVerifier`)

### Minimal Prompt & Response Schema (`COMPACT_TRIAGE_PROMPT`)

```json
{
  "overlay": "none|cookie|modal|auth|captcha|security|unknown",
  "blocking": "yes|no|unknown",
  "loading": "yes|no|unknown",
  "error": "yes|no|unknown",
  "handoff": "none|auth|captcha|security|approval|unknown"
}
```

- **Removed from routine triage:** `important_regions[]`, coordinates, free-form reasoning, page summaries, next-action planning.
- **Strict validation (`parse_compact_triage`):**
  - `finish_reason == "length"` → `raw_valid=False, truncated=True`, all fields `unknown`.
  - Missing key / invalid enum / malformed JSON → `raw_valid=False, malformed=True`, all fields `unknown`.
  - Never converts malformed, truncated, or missing fields into `"none"` / `"no"` clear-state credit.
- **Legacy diagnostic mode retained:** `SceneTriageMode.FULL_SCENE_DIAGNOSTIC` kept solely for apples-to-apples calibration comparison.

---

## 2. Scoped Cache Keys & Freshness Invalidation

`VisualSceneObserver` now computes an explicit 19-tuple `_SceneCacheKey`:
`(runtime_id, task_id, intent_revision, browser_session_id, tab_id, frame_id_dom, document_id, document_epoch, url_base, dom_fingerprint, safety_generation, consent_generation, privacy_policy_generation, viewport_width, viewport_height, device_scale_factor, zoom_factor, triage_mode, prompt_kind)`

- Identical image SHA-256 hashes **cannot** reuse cache across revoked consent, navigation, task switch, safety reset, different question/prompt_kind, viewport change, or unrelated browser session.
- Mid-inference `active_doc_provider`, `consent_gen_provider`, `safety_gen_provider`, `is_cancelled`, and `suspend_for_human()` checks discard delayed VLM responses (`late_vlm_result_discarded`).

---

## 3. Volatile Image Preprocessing

`prepare_scene_image(image_bytes, max_edge=..., encode_format=..., jpeg_quality=...)` runs strictly in RAM (`io.BytesIO` + Pillow bilinear resize), preserving aspect ratio and recording original vs encoded dimensions & byte sizes without writing to disk.

---

## 4. Source Files Modified / Added

- **Modified:**
  - [contracts/perception.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/perception.py) — added `SceneTriageMode`, `TriageTriState`, `ObstructionKind`, `CompactSceneTriage`, `DimensionAuthority`, `DeterministicObstructionReport`, extended `SceneDOMReconciliation` and `VisualSceneObservation` (backwards compatible, pure stdlib+typing).
  - [perception/scene_observer.py](file:///c:/Users/kvred/projects/ai-assistant/perception/scene_observer.py) — compact triage default, strict parser, scoped cache keys, per-dimension reconciliation fixing S01/S04/S06/S08/S09, `prepare_scene_image()`, `should_trigger_adaptive_triage()`, mid-inference doc/consent/safety discard.
  - [perception/\_\_init\_\_.py](file:///c:/Users/kvred/projects/ai-assistant/perception/__init__.py) — exports new V1.1 helpers.
  - [capabilities/browser/scene_shadow.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/scene_shadow.py) — wires compact triage, `obstruction`, full scope fields, `semantic_ambiguity`, `structured_requests_clarification`, `finish_reason`, and `dimension_authorities` (shadow-only, zero dispatch, zero `aria_snapshot()`).
  - [tests/perception/test_visual_scene_observer.py](file:///c:/Users/kvred/projects/ai-assistant/tests/perception/test_visual_scene_observer.py) — expanded to 14 deterministic tests covering all V1.1 contracts and invariants.
- **Added:**
  - [capabilities/browser/obstruction_detector.py](file:///c:/Users/kvred/projects/ai-assistant/capabilities/browser/obstruction_detector.py) — read-only DOM/geometry obstruction detector (`elementFromPoint`, Shadow DOM piercing, top-layer `<dialog>`, fixed/sticky coverage, task-portal & benign-toast differentiation) + shadow verifier helper.
  - `scratch/run_v11_live_suite.py` — reproducible live calibration, 32 held-out, adaptive triage, and sustained benchmark runner (kept in `scratch/` per repository hygiene; sanitized summary under `docs/audits/phase_v1_1/`).
  - `config/settings.py` — untouched from Phase V1 defaults (`SAM_VISUAL_SCENE_OBSERVER_ENABLED=0`, `SAM_VISUAL_SCENE_SHADOW_MODE=1`, `SAM_BROWSER_EXECUTION_MODE=structured`, `SAM_VISUAL_ESCALATION_ENABLED=0`).
