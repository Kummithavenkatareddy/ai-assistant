# 02 — Model Server Selection & Engine Evaluation (Phase P-ENV)

## 1. Evaluated Inference Engines

| Engine | Windows Native Binary | Intel Arc 140V GPU | Reuse SAM Existing OV IR (`qwen3-4b-instruct-2507-int4-ov`) | VLM (`Qwen3-VL`) + Base64 Image | OpenAI `/v1/chat/completions` + Structured JSON | Selection Decision |
|---|---|---|---|---|---|---|
| **OpenVINO Model Server (`v2026.5.1`)** | Verified (`ovms_windows.zip`, `141.0 MB`, SHA256 verified) | Verified native `GPU` + `CPU` + `NPU` backend (`openvino_genai 2026.5.1.0`) | Verified (`--model_path` reads existing folder in place with zero copy/write) | Verified (`VLM_CB` + base64 PNG/JPEG + `--max_image_decode_pixels`) | Verified (`/v1/chat/completions`, `/v1/models`, `json_object`, SSE streaming, `/v2/health/live` & `/ready`) | **SELECTED** |
| **OpenVINO GenAI + FastAPI Wrapper** | Supported (`openvino-genai 2026.3/2026.5`) | Supported via `LLMPipeline` / `VLMPipeline` | Supported | Supported via `VLMPipeline` | Requires building & maintaining custom OpenAI request/SSE/queue/XGrammar adapter | Not needed (OVMS provides this natively in C++) |
| **llama.cpp (`llama-server`)** | Prebuilt Windows Vulkan releases | Vulkan works; SYCL requires heavy oneAPI/build setup | **No** (requires GGUF conversion/redownload + separate `--mmproj` GGUF) | GGUF + `--mmproj` required | OpenAI-compatible + grammar | Rejected as primary (would duplicate existing IR weights as GGUF) |
| **Ollama** | Native Windows MSI | Requires `OLLAMA_VULKAN=1` + `OLLAMA_IGPU_ENABLE=1`; historically prone to iGPU detection edge cases | **No** (proprietary GGUF blob store; cannot consume SAM's OpenVINO IR directly) | Supports GGUF VLMs | OpenAI-compatible (`/v1`) | Rejected (cannot reuse existing OpenVINO IR weights) |

---

## 2. Empirical OVMS `v2026.5.1` Verification Evidence

Tested `C:\Users\kvred\projects\sam-model-runtime\engines\ovms\ovms\ovms.exe` directly against SAM's hardware and models:

1. **Zero Weight Duplication / Zero `ai-assistant/models/` Modification:** Launching `ovms.exe --model_path C:\Users\kvred\projects\ai-assistant\models\conversation\qwen3-4b-instruct-2507-int4-ov --task text_generation --target_device GPU --cache_dir C:\Users\kvred\projects\sam-model-runtime\cache\...` compiled and served directly from SAM's existing folder, storing GPU kernel blobs only under `sam-model-runtime\cache\`.
2. **Cold vs. Warm Startup Speed (`GPU`):**
   - `Qwen3-4B-Instruct-2507`: `14.38s` cold compile -> `2.08–2.63s` warm load
   - `Qwen3-VL-4B-Instruct`: `20.31s` cold compile -> `2.71–3.70s` warm load
3. **OpenAI Endpoint Contract Fidelity:**
   - `/v1/models` returns loaded model ID (`200 OK`) — compatible with SAM `OpenAICompatibleAdapter.check_availability()`.
   - `/v1/chat/completions` supports text, multimodal base64 `image_url`, streaming SSE (`stream=True`), `response_format={"type": "json_object"}`, `max_tokens`, and `temperature`.
   - Distinguishes server liveness (`/v2/health/live`) from model readiness (`/v2/health/ready` + `/v1/models` populated).
4. **Loopback & Decompression Safeguards:**
   - Enforces `--rest_bind_address 127.0.0.1` in `sam-model-runtime`.
   - Bounds memory via `--cache_size` (1–2 GB), `--max_num_seqs 2`, and `--max_image_decode_pixels 16777216`.

---

## 3. Model Candidates Evaluated (Hugging Face Metadata & Local Test)

| Candidate Repo | Revision / Tag | Format & Quant | Disk Size | License | Decision |
|---|---|---|---|---|---|
| `anubhav200/Qwen3-4B-Instruct-2507-openvino-int4` | Existing local (`qwen3-4b-instruct-2507-int4-ov`) | OpenVINO IR INT4 | `2,184.8 MB` | `apache-2.0` | **Reused in place** (Reasoning baseline) |
| `OpenVINO/Qwen3-VL-4B-Instruct-int4-ov` | `3ffb805d532a250e5010c5aa5ce6579e60b31d71` | OpenVINO IR INT4 (`qwen3_vl`, `262k` max pos) | `2,964.0 MB` | `apache-2.0` | **Downloaded & Verified** (Vision + Unified candidate) |
| `OpenVINO/Qwen3-VL-2B-Instruct-int4-ov` | `f7fb2837b4` | OpenVINO IR INT4 | `1,704.6 MB` | `apache-2.0` | Optional lighter catalog entry (not downloaded) |
| `OpenVINO/LFM3-VL-2B-int4-gq-ov` | `main` | OpenVINO IR INT4_SYM (`custom_code`, NPU target) | `1,433.9 MB` | `lfm1.0` | Optional NPU catalog entry; deferred (custom license + `custom_code`) |
| `OpenVINO/Qwen3-VL-8B-Instruct-int4-ov` | `0df43fcfc1` | OpenVINO IR INT4 | `5,209.0 MB` | `apache-2.0` | Rejected for default local residency (~5.2 GB disk; too heavy with 32 GiB shared RAM + Voice NPU) |

---

## 4. Known Limitations of Selected Engine

1. **No In-Process Hot-Swap Inside Single OVMS CLI Process:** When switching `--model_path` or role config via `switch-model.ps1`, OVMS cleanly terminates the role process (`stop-model`) and relaunches with warm GPU cache (`~2.1–3.7s`). Multi-model dynamic `config.json` + `--idle_unload_timeout_seconds` remains supported by OVMS if needed in a later phase.
2. **Windows Job Object Lifetime Under Non-Interactive Runners:** Inside restricted automation harnesses that terminate process trees on subshell exit, spawned OVMS processes exit with the shell unless launched in a persistent console or daemon context. In normal Windows PowerShell sessions (`DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP`), `start-model.ps1` persists cleanly across commands.
3. **Host Request Timeouts Enforced Client-Side:** OVMS relies on client HTTP timeouts (enforced in SAM `OpenAICompatibleAdapter`) and bounded `--max_num_seqs` queueing rather than a server-side per-request wall-clock flag.
