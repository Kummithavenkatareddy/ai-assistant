# Sam Configuration Guide (Developer Reference)

This document provides developer instructions for configuring and selecting Speech-to-Text (STT) backends, execution devices, models, and caching mechanisms in Sam without requiring any UI dialogs or setup wizards.

---

## Startup Architecture & Lifecycle Invariant

Sam strictly enforces a unidirectional startup sequence:

```
Application Starts
       ↓
Detect Available Hardware (OpenVINO NPU/GPU/CPU, CUDA, System RAM)
       ↓
Resolve Effective STT Configuration (Settings JSON + Environment Overrides)
       ↓
Validate Configuration & Model Paths
       ↓
Initialize ONLY the Selected STT Provider / Model
       ↓
Initialize Remaining Sam Subsystems (Voice Pipeline, LLM, Agents, UI)
       ↓
Normal Runtime
```

**Key Invariants:**
- Faster-Whisper CPU is **NEVER** initialized merely as an implicit default if OpenVINO/NPU is selected.
- OpenVINO NPU/GPU is **NEVER** compiled or loaded if Faster-Whisper CPU is selected.
- Exactly **one** STT provider and model is initialized during bootstrap.

---

## Configuration Location

The primary configuration file is located at:
```
config/settings.json
```

All settings can also be overridden via environment variables for rapid developer testing without editing files.

---

## STT Configuration Fields

Below are the primary keys in `config/settings.json` under the `"stt"` dictionary:

| Field | Type | Allowed Values | Default | Description |
|---|---|---|---|---|
| `provider` | string | `"openvino"`, `"faster_whisper"`, `"sarvam"` | `"openvino"` | Primary STT engine to use. |
| `device` | string | `"NPU"`, `"GPU"`, `"CPU"`, `"AUTO"` | `"NPU"` | Target compute accelerator for inference. |
| `model` | string | `"large-v3"`, `"medium"`, `"small"`, `"base"` | `"large-v3"` | Whisper model architecture size/variant. |
| `openvino_model_path` | string | Path string | `"models/stt/openvino-whisper-large-v3-int8"` | Directory containing OpenVINO IR files (`openvino_model.xml`, `openvino_tokenizer.xml`). |
| `openvino_cache_dir` | string | Path string | `"models/cache/openvino"` | Directory where compiled OpenVINO model blobs (`.blob` / `.cl_cache`) are stored. |
| `enable_cache` | boolean | `true`, `false` | `true` | When true, compiled model blobs are cached for instant warm startups. |
| `fallback_devices` | list | `["GPU", "CPU"]` | `["GPU", "CPU"]` | Ordered fallback devices if primary hardware is unavailable in AUTO mode. |
| `fallback_to_cpu` | boolean | `true`, `false` | `true` | Allows falling back to CPU if requested accelerator fails initialization. |
| `compute_type` | string | `"int8"`, `"float16"`, `"float32"` | `"int8"` | Quantization precision level. |
| `language` | string | `"en"`, `"auto"`, or ISO code | `"en"` | Language code for transcription. |
| `initial_prompt` | string | String | *(domain keywords)* | Context bias prompt (automatically omitted on NPU to maintain static shape compatibility). |

---

## Environment Variable Overrides

For quick command-line switching during development or testing, set the following environment variables:

| Environment Variable | Equivalent Config Key | Example |
|---|---|---|
| `SAM_STT_PROVIDER` | `stt.provider` | `set SAM_STT_PROVIDER=openvino` |
| `SAM_STT_DEVICE` | `stt.device` | `set SAM_STT_DEVICE=NPU` |
| `SAM_STT_MODEL` | `stt.model` | `set SAM_STT_MODEL=large-v3` |
| `SAM_OPENVINO_MODEL_PATH` | `stt.openvino_model_path` | `set SAM_OPENVINO_MODEL_PATH=models/stt/openvino-whisper-large-v3-int8` |
| `SAM_STT_CACHE_DIR` | `stt.openvino_cache_dir` | `set SAM_STT_CACHE_DIR=models/cache/openvino` |
| `SAM_STT_ENABLE_CACHE` | `stt.enable_cache` | `set SAM_STT_ENABLE_CACHE=true` |

---

## Developer How-To: Switching STT Configurations

### 1. Run on Intel NPU with OpenVINO Whisper Large-v3 (Default / Recommended for Intel Core Ultra)

In `config/settings.json`:
```json
{
  "stt": {
    "provider": "openvino",
    "device": "NPU",
    "model": "large-v3",
    "openvino_model_path": "models/stt/openvino-whisper-large-v3-int8",
    "enable_cache": true
  }
}
```

Or via PowerShell:
```powershell
$env:SAM_STT_PROVIDER="openvino"
$env:SAM_STT_DEVICE="NPU"
python main.py
```

### 2. Run on GPU with OpenVINO Whisper Large-v3 (Intel Arc / iGPU)

In `config/settings.json`:
```json
{
  "stt": {
    "provider": "openvino",
    "device": "GPU",
    "model": "large-v3",
    "openvino_model_path": "models/stt/openvino-whisper-large-v3-int8",
    "enable_cache": true
  }
}
```

Or via PowerShell:
```powershell
$env:SAM_STT_PROVIDER="openvino"
$env:SAM_STT_DEVICE="GPU"
python main.py
```

### 3. Run on CPU with OpenVINO Whisper Large-v3

In `config/settings.json`:
```json
{
  "stt": {
    "provider": "openvino",
    "device": "CPU",
    "model": "large-v3",
    "openvino_model_path": "models/stt/openvino-whisper-large-v3-int8"
  }
}
```

Or via PowerShell:
```powershell
$env:SAM_STT_PROVIDER="openvino"
$env:SAM_STT_DEVICE="CPU"
python main.py
```

### 4. Run on CPU with Faster-Whisper (CTranslate2 Baseline)

In `config/settings.json`:
```json
{
  "stt": {
    "provider": "faster_whisper",
    "device": "cpu",
    "model": "large-v3",
    "compute_type": "int8"
  }
}
```

Or via PowerShell:
```powershell
$env:SAM_STT_PROVIDER="faster_whisper"
$env:SAM_STT_DEVICE="cpu"
python main.py
```

### 5. Automatic Hardware Detection Mode (`AUTO`)

When `device` is set to `"AUTO"`:
1. Detects available OpenVINO devices (`NPU`, `GPU`, `CPU`).
2. If `NPU` is available, selects `OPENVINO` on `NPU`.
3. If `GPU` is available and NPU is absent, selects `OPENVINO` on `GPU`.
4. If neither is available, falls back to `FASTER_WHISPER` on `CPU`.
5. Resolution happens **BEFORE** any provider or model is loaded into memory.

```json
{
  "stt": {
    "provider": "openvino",
    "device": "AUTO"
  }
}
```

---

## Model Blob Caching & Performance Notes

- **Cold Compilation**: The first time Whisper Large-v3 compiles for NPU, OpenVINO compiles the neural network graphs (~200s).
- **Persistent Cache**: Compiled binaries are cached in `models/cache/openvino` alongside a `cache_manifest.json` descriptor.
- **Warm Startup**: Subsequent launches load the cached blob directly in under 1 second.
- **Cache Invalidation**: If the OpenVINO model weights or device architecture change, the manifest checksum triggers an automatic clean re-compilation.
