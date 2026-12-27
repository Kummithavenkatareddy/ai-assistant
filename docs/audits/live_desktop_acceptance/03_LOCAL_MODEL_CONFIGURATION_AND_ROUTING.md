# Live Desktop Acceptance — 03. Local Model Configuration and Routing

## 1. Authoritative Controlled-Session Overrides (`ui/launcher.py:build_backend_env`)

Production `config/settings.json` defaults are **preserved untouched**. For `--profile B` (launcher default), `ui/launcher.py` passes explicit environment overrides to `main.py`:

| Environment Variable | Value | Effect |
|---|---|---|
| `SAM_MODEL_PROFILE` | `B` | Resolves to `UNIFIED_MULTIMODAL` |
| `SAM_LLM_MODE` | `LOCAL` | Resolves to `LOCAL_FIRST` |
| `SAM_LOCAL_ENDPOINT_MODE` | `1` | Connects to external HTTP OVMS (zero duplicate in-process weights) |
| `SAM_ALLOW_CLOUD_FALLBACK` | `0` | Blocks fallback to Gemini / OpenRouter |
| `SAM_ALLOW_CLOUD_INFERENCE` | `0` | Blocks cloud inference |
| `SAM_REASONING_BASE_URL` | `http://127.0.0.1:8101/v1` | Unified local reasoning endpoint |
| `SAM_VISION_BASE_URL` | `http://127.0.0.1:8101/v1` | Unified local vision endpoint |
| `SAM_UNIFIED_MODEL` | `Qwen3-VL-4B-Instruct` | Canonical model ID in `profiles.json` |
| `SAM_REASONING_MODEL` | `Qwen3-VL-4B-Instruct` | Matches OVMS `/v1/models` |
| `SAM_VISION_MODEL` | `Qwen3-VL-4B-Instruct` | Matches OVMS `/v1/models` |
| `SAM_PERCEPTION_ALLOW_CLOUD_VISION` | `0` | Cloud vision strictly disabled |
| `SAM_VISUAL_ESCALATION_ENABLED` | `0` | Visual coordinate escalation strictly disabled |
| `SAM_AUDIO_MODE` | `BACKEND_MIC` | Physical mic owned by backend for standalone dock |
| `SAM_AUTO_START_MIC` | `0` | Never records on startup before explicit user action |

## 2. Effective Runtime Verification (`summary_live_acceptance.json`)

| Config / Probe | Verified Value |
|---|---|
| `get_model_profile()` | `UNIFIED_MULTIMODAL` |
| `get_local_endpoint_1()` | `http://127.0.0.1:8101/v1` |
| `get_local_model_1()` | `Qwen3-VL-4B-Instruct` |
| `get_vision_provider()` | `local_1` |
| `is_cloud_inference_allowed()` | **`False`** |
| OVMS `/v1/models` | `["Qwen3-VL-4B-Instruct"]` (`model_verified=True`) |
| Direct reasoning probe | HTTP `200`, `model=Qwen3-VL-4B-Instruct`, `981.7 ms`, `LOCAL_OK` verified |
| Direct vision probe | HTTP `200`, `model=Qwen3-VL-4B-Instruct`, `2,118.7 ms`, `"SAM TEST OK"` verified |
| Canonical `POST /api/commands` (`"hello sam"`) | `[AI_GATEWAY] PROVIDER_SUCCESS provider=LOCAL_CONVERSATION model=local:Qwen3-VL-4B-Instruct latency_ms=3054.2` |

Zero Gemini, OpenRouter, or paid-provider requests occurred.

## 3. Legacy `VisionManager` Log Note

`core/vision_manager.py:65` still retains `provider_name="gemini"` as an unused legacy constructor default, which previously produced misleading startup logs. It now logs `effective_gateway_vision_provider` and `model_profile` so startup logs accurately reflect `local_1` / `UNIFIED_MULTIMODAL`.
