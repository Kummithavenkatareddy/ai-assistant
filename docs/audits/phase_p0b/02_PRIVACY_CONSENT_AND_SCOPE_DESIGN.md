# Phase P0-B — Privacy, Consent, and Scope Design

**Phase:** P0-B (`Continuous Local Visual Perception Foundation`)  
**Repository:** `c:\Users\kvred\projects\ai-assistant` (`automation/browser`)  

## 1. Core Security & Privacy Invariants

Continuous local perception in SAM is governed by strict fail-closed controls enforced across [contracts/perception.py](file:///c:/Users/kvred/projects/ai-assistant/contracts/perception.py), [perception/privacy.py](file:///c:/Users/kvred/projects/ai-assistant/perception/privacy.py), [perception/ring.py](file:///c:/Users/kvred/projects/ai-assistant/perception/ring.py), and [perception/service.py](file:///c:/Users/kvred/projects/ai-assistant/perception/service.py):

1. **Disabled by default (`SAM_ENABLE_CONTINUOUS_PERCEPTION=0`):**
   - Verified via `is_continuous_perception_enabled()` and `get_perception_config()` in [config/settings.py](file:///c:/Users/kvred/projects/ai-assistant/config/settings.py#L897-L959).
   - Enabling the feature flag moves initial state only from `DISABLED` to `PAUSED`; **zero pixels are captured** until explicit `ObservationConsent` is granted.
2. **No automatic startup restoration or passive wake-word escalation:**
   - `AppRuntime` (`bootstrap/composition.py`) constructs `PerceptionService` with `_consent = None`. Startup recovery cannot restore prior capture consent, and passive wake-word listening does not activate screen observation.
3. **Trusted diagnostic consent control only:**
   - Activation is exposed strictly via token-authenticated FastAPI endpoints (`POST /api/perception/start`, `pause`, `revoke`, `stop`, and `GET /api/perception/status` in [server/router.py](file:///c:/Users/kvred/projects/ai-assistant/server/router.py#L1189-L1308)) and never registered as an unrestricted LLM-callable `ToolRegistry` tool.
4. **Cloud fallback remains disabled (`SAM_PERCEPTION_ALLOW_CLOUD_VISION=0`):**
   - `is_perception_cloud_vision_allowed()` requires both `SAM_ALLOW_CLOUD_INFERENCE=1` AND explicit `SAM_PERCEPTION_ALLOW_CLOUD_VISION=1`, plus per-consent `cloud_vision_allowed=True`. Default diagnostic routes enforce `cloud_vision_allowed=False`.

## 2. Seven-Layer Observation Privacy Pipeline

Implemented cleanly in `ObservationPrivacyPolicy` ([perception/privacy.py](file:///c:/Users/kvred/projects/ai-assistant/perception/privacy.py#L109-L296)):

| Layer | Checkpoint | Mechanism & Fail-Closed Behavior |
|---|---|---|
| **Layer 1** | Feature gate & active consent | Checks `enabled`, `consent is not None`, `not consent.revoked`, and monotonic `now < expires_monotonic`. |
| **Layer 2** | Pre-grab surface & overlap inspection | Classifies foreground/target surface via `classify_surface()` and iterates all visible overlapping windows (`_rects_intersect`) against target bounds. Blocks on `SENSITIVE_APP`, `AUTH_DIALOG`, `CREDENTIAL_FIELD`, `PRIVATE_BROWSING`, `SCREEN_LOCKED`, `EXCLUDED`, `UNKNOWN_FAIL_CLOSED`, `MINIMIZED_WINDOW`, and `SCOPE_MISMATCH`. |
| **Layer 3** | OS-enforced scoped acquisition | `CaptureScope` coerces `allow_monitor_fallback = False` for `WINDOW` scopes (`contracts/perception.py`). `MssCaptureBackend` calls `PrintWindow(PW_RENDERFULLCONTENT)` rather than silently cropping a full monitor grab. |
| **Layer 4** | Post-grab TOCTOU revalidation | Re-inspects active foreground surface, overlapping windows, `consent_generation`, `policy_generation`, and monotonic expiration *after* pixels arrive (`validate_after_acquisition`). Any switch/revocation discards pixels immediately before `ChangeGate`/compression. |
| **Layer 5** | Volatile RAM retention fence | `FrameRing.push()` rejects `privacy_class != PUBLIC`, oversized frames, and mismatched `capture_session_generation`. Re-validates consent & generation immediately before `push()`. |
| **Layer 6** | Retrieval-time revalidation | `PerceptionService.get_observation()` re-checks state (`DISABLED`/`PAUSED`/`PRIVACY_BLOCKED`), consent validity, live foreground sensitivity when `include_image_bytes=True`, generation fences, and `capture_start_monotonic > require_captured_after_monotonic`. |
| **Layer 7** | Explicit model disclosure boundary | `authorize_model_egress()` permits disclosure ONLY when `privacy_class == PUBLIC`, and blocks cloud egress unless config flag + consent both opt in. `VisionManager.analyze_recent_observation()` re-checks cancellation & consent generation post-inference before returning text. |

## 3. Sensitive Surface Coverage & Fail-Closed Classification

`ObservationPrivacyPolicy.classify_surface()` handles:
- **Password managers & system security apps (`_SENSITIVE_APP_NAMES`):** `1password.exe`, `bitwarden.exe`, `keepass.exe`, `keepassxc.exe`, `lastpass.exe`, `dashlane.exe`, `enpass.exe`, `nordpass.exe`, `roboform.exe`, `protonpass.exe`, `credentialuibroker.exe`, `consent.exe`, `tor.exe`.
- **Screen lock & secure desktop:** `lockapp.exe`, `logonui.exe`, `OpenInputDesktop` check (`is_win32_screen_locked_or_secure_desktop`).
- **Private browsing (`_PRIVATE_BROWSING_MARKERS`):** `"inprivate"`, `"incognito"`, `"private browsing"`, `"[private]"`, `"tor browser"`.
- **Auth/credential & banking/payment contexts (`_AUTH_OR_CREDENTIAL_RE`, `_BANKING_OR_PAYMENT_RE`)** and user-supplied `SAM_PERCEPTION_EXCLUDED_APPS`.
- **Unknown identity (`UNKNOWN_FAIL_CLOSED`):** Missing surface metadata, empty app+title, or `"unknown"` application identity fail closed cleanly.

## 4. Non-Persistence & Telemetry Scrubbing Guarantees

- **Zero disk/DB/EventBus image leaks:** `FrameMetadata.to_public_dict()` serializes a SHA-256 16-char digest (`hash_title_identifier`) instead of raw window titles and omits `window_title_raw`, `browser_url_raw`, and `rgb_bytes` (`field(default=..., repr=False)`).
- **`events/telemetry.py` (`_SENSITIVE_KEYS`):** Added `"rgb_bytes"`, `"image_bytes"`, `"encoded_image_bytes"`, `"screenshot_bytes"`, `"image_b64"`, `"window_title_raw"`, and `"browser_url_raw"` to `redact_sensitive_fields()`.
- **Documented CPython memory caveat:** `FrameRing` clears Python object references immediately on `purge()`, revocation, or `PRIVACY_BLOCKED`, calling back no retained buffers; however, CPython immutable `bytes` memory pages cannot be cryptographically zeroed from pure Python and await allocator reuse/GC.
