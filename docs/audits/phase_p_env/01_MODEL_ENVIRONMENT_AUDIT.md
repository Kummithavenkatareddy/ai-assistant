# 01 — Model Environment Audit (Phase P-ENV)

**Date:** 2026-12-16  
**Workspace:** `c:\Users\kvred\projects\ai-assistant` (branch `automation/browser`, commit `fc3ad19`)

---

## 1. Verified Host Hardware & OS Inventory

| Component | Measured / Verified Value | Notes |
|---|---|---|
| Host Model | HP OmniBook 7 17.3" | Windows 11 Home (`10.0.26300`) |
| CPU | `Intel(R) Core(TM) Ultra 7 258V` (8 cores / 8 threads) | Lunar Lake SoC |
| GPU (iGPU) | `Intel(R) Arc(TM) 140V GPU (16GB)` | Driver `32.0.101.8801` (`2026-05-12`); unified shared RAM, NOT discrete VRAM |
| NPU | `Intel(R) AI Boost` | Driver `32.0.100.4841` (`2026-07-24`) |
| System RAM | `32,384.6 MB` (`33,957,662,720` bytes / ~`31.63 GiB`) | Baseline available free RAM during session: `14.7–15.5 GB` |
| Disk (`C:`) | `93.35 GB` free (`382.07 GB` used) pre-download | ~`90 GB` free after OVMS (`141 MB` zip) + `Qwen3-VL-4B-Instruct-int4-ov` (`2,964 MB`) |
| OpenVINO Devices (`ov.Core`) | `['CPU', 'GPU', 'NPU']` | Verified in `ai-assistant/agent` venv |

---

## 2. Python, Libraries, Ports & Existing Model Assets

- **SAM Application Venv (`c:\Users\kvred\projects\ai-assistant\agent`):**
  - Python `3.14.3` (kept isolated and unmodified)
  - `openvino==2026.3.0-22451-8a17657b995-releases/2026/3`, `openvino-genai==2026.3.0.0`, `openvino-tokenizers==2026.3.0.0`, `torch==2.13.0+xpu`, `transformers==5.15.1`, `fastapi==0.138.0`, `uvicorn==0.49.0`, `pydantic==2.13.4`, `pydantic-ai-slim==2.66.0`, `google-genai==2.10.0`, `httpx==0.28.1`
  - Node.js `v24.14.0`
- **Isolated Runtime Venv (`c:\Users\kvred\projects\sam-model-runtime\.venv`):**
  - Python `3.14.3` with lightweight lifecycle/benchmark packages (`requests`, `pillow`, `huggingface-hub`, `psutil`, `pydantic`, `pytest`, `fastapi`, `uvicorn`)
- **Pre-existing Listening Engine Check:**
  - `ovms`, `ollama`, and `llama-server` were NOT installed on PATH. Ports `8000, 8101, 8102, 8765, 11434, 9000` had no active listeners at audit start.
- **Pre-existing Downloaded SAM Models (`c:\Users\kvred\projects\ai-assistant\models\`):**
  - `models\conversation\qwen3-4b-instruct-2507-int4-ov` (`2,184.8 MB` via `conversation/`, full OpenVINO IR INT4 + tokenizer + `chat_template.jinja`) — **reused in place without duplication**
  - `models\stt\openvino-whisper-large-v3-int8` (`1,495.8 MB` in `stt/`, OpenVINO Whisper on `NPU`)
  - `models\kokoro` (`337.4 MB`: `kokoro-v1.0.onnx`, `voices-v1.0.bin`)
  - `models\wakeword` (`2.7 MB`: `hey_sam.onnx`, `embedding_model.onnx`, `melspectrogram.onnx`, `hey_sam.tflite`)
  - `models\cache` (`6,213.8 MB` including `laya` & OpenVINO `auto/cpu/gpu/npu` compiled blobs)

---

## 3. Baseline SAM Voice Resource Consumption (Measured Co-Residency)

Measured via `sam-model-runtime/tests/measure_voice_coresidency.py` on this machine:

| Component | Device | Measured SAM RSS Footprint | Cold Load / Inference Notes |
|---|---|---|---|
| Base SAM Python runtime (`+ Kokoro TTS`) | CPU ONNX | `183.6 MB` | `TTSRuntime._ensure_kokoro()` loaded in `1.54s` (`+164.7 MB` delta from base Python) |
| Whisper `large-v3` (`openvino-whisper-large-v3-int8`) | `NPU` (`Intel AI Boost`) | `+4,357.2 MB` -> `4,387.7 MB` total | NPU cold compile took `207.07s` when blob regenerated; warm NPU inference took `730.9 ms` concurrently with active OVMS GPU inference |
| Combined STT (`NPU`) + Kokoro (`CPU ONNX`) | `NPU` + `CPU` | `4,893.8–5,294.3 MB` | Offloading LLM/VLM out of SAM keeps SAM's non-voice RSS at `186–189 MB` and prevents GPU/NPU contention |

---

## 4. Compatibility Assessment

- Because Arc 140V is an integrated GPU sharing `31.63 GiB` host RAM, and Whisper `large-v3` (`NPU`) + Kokoro (`CPU`) consume up to ~`5.3 GB` RSS inside SAM while Windows + desktop apps consume ~`15–17 GB`, simultaneous resident multi-4B processes push free RAM down to ~`4.7 GB`.
- Strict bounded KV cache (`--cache_size 1`–`2` GB) and preferring either a **Unified 4B VLM (`Profile B`)** or **on-demand local VLM (`Profile A` with selective start/stop)** fit cleanly within thermal and memory envelopes without altering SAM's `agent\` venv or drivers.
