# Phase P1-D2 — Screenshot Authorization Regression Audit

## 1. Enforced Authorization Boundaries (`capabilities/browser/visual_fallback.py`)

`validate_browser_screenshot_permission()` fails closed across all 4 lifecycle checkpoints (before screenshot acquisition, before VLM disclosure, after VLM response, and immediately before click dispatch):

- **Caller Boolean cannot grant authority:** `caller_consent_flag=False` always denies; `caller_consent_flag=True` NEVER bypasses live policy.
- **Missing / detached runtime auth (`require_runtime_auth=True`):** Fails closed with `PRIVACY_BLOCKED` / `MISSING_RUNTIME_PERCEPTION_AUTH` when `perception_service is None`.
- **Browser session change:** Fails closed with `STALE_OBSERVATION` / `BROWSER_SESSION_MISMATCH` when `expected_browser_session_id != browser_session_id`.
- **Revoked consent:** Fails closed with `PRIVACY_BLOCKED` when attached `PerceptionService` reports `consent_active=False` or invalid consent.
- **Sensitive page shift / cloud disclosure:** Fails closed with `PRIVACY_BLOCKED` for restricted schemes (`chrome://`, `about:config`, `file://`, `credentials`) and blocks cloud egress (`local_only=False`) on sensitive URLs/DOM fields.
- **Safety generation bump:** Rejects stale safety generations after emergency stop + trusted reset.
- **Tool-layer privacy-first order:** `capabilities/browser/tools.py` runs `assess_browser_privacy()` **before** `engine.screenshot()`, blocks disk writes on sensitive pages, and strips raw `bytes_b64` / `png_bytes`.

## 2. Verified Tests

- `tests/execution/test_p1d2_overlay_and_auth.py::test_p1d2_screenshot_auth_fails_closed_when_detached_or_session_changed`: **PASSED**
- `tests/execution/test_p1d_grounding_hardening.py::test_p1d0_permission_provenance_cannot_be_bypassed_by_caller_boolean`: **PASSED**
- `tests/perception/test_perception_service_and_vision.py`: **`7/7` PASSED**
