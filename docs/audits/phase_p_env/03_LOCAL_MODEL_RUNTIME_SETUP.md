# 03 — Independent Local Model Runtime Setup (`sam-model-runtime`)

## 1. Directory Structure

Created strictly outside `ai-assistant` at `c:\Users\kvred\projects\sam-model-runtime\`:

```text
sam-model-runtime/
├── .env.example
├── .gitignore
├── README.md
├── requirements.txt
├── app/
│   ├── __init__.py
│   └── runtime_manager.py
├── configs/
│   ├── models.json
│   └── profiles.json
├── scripts/
│   ├── setup-runtime.ps1
│   ├── list-models.ps1
│   ├── list-profiles.ps1
│   ├── download-model.ps1
│   ├── start-model.ps1
│   ├── stop-model.ps1
│   ├── status.ps1
│   ├── switch-model.ps1
│   ├── restart-model.ps1
│   ├── run-smoke-tests.ps1
│   └── run-benchmarks.ps1
├── tests/
│   ├── smoke_test_endpoints.py
│   ├── verify_sam_e2e.py
│   └── measure_voice_coresidency.py
├── benchmarks/
│   ├── __init__.py
│   ├── reasoning_bench.py
│   ├── vision_bench.py
│   ├── run_p_env_benchmarks.py
│   ├── fixtures/              (16 synthetic UI screenshots V01-V16)
│   └── results/               (measured JSON results)
├── engines/ovms/              (gitignored; OVMS v2026.5.1 portable binary)
├── models/                    (gitignored; downloaded Qwen3-VL-4B-Instruct-int4-ov)
├── cache/                     (gitignored; OpenVINO GPU compiled blobs)
├── logs/                      (gitignored; per-role OVMS server logs)
└── run/                       (gitignored; pids.json tracking spawned processes only)
```

---

## 2. Configured Endpoints & Hardware Safeguards

- **Reasoning Endpoint (`role=reasoning`):** `http://127.0.0.1:8101/v1` — default model `Qwen3-4B-Instruct-2507` (reusing `c:\Users\kvred\projects\ai-assistant\models\conversation\qwen3-4b-instruct-2507-int4-ov`)
- **Vision Endpoint (`role=vision`):** `http://127.0.0.1:8102/v1` — default model `Qwen3-VL-4B-Instruct` (`c:\Users\kvred\projects\sam-model-runtime\models\qwen3-vl-4b-instruct-int4-ov`)
- **Unified Multimodal Endpoint (`role=unified`):** `http://127.0.0.1:8101/v1` — default model `Qwen3-VL-4B-Instruct` serving both text and image+text requests
- **Default OVMS Runtime Caps:**
  - Bind host: `127.0.0.1` loopback (non-loopback rejected unless `--allow-remote`)
  - Target device: `GPU` (Intel Arc 140V)
  - KV Cache cap: `1–2 GB` (`--cache_size`)
  - Max concurrent sequences: `2` (`--max_num_seqs`)
  - Max decoded image pixels: `16,777,216` (`--max_image_decode_pixels`)
  - Port conflict detection via `socket.connect_ex` before process spawn
  - Safe shutdown (`stop-model.ps1`) checks BOTH `pid` AND `create_time` + `"ovms"` executable name before terminating

---

## 3. Configured Profiles (A–E) in `configs/profiles.json`

| Profile | Name | Reasoning Endpoint / Model | Vision Endpoint / Model | Cloud Escalation | Paid Fallback |
|---|---|---|---|---|---|
| **A** | `separate_local` | `127.0.0.1:8101/v1` (`Qwen3-4B-Instruct-2507`) | `127.0.0.1:8102/v1` (`Qwen3-VL-4B-Instruct`) | Privacy-gated (`gemini` -> `openrouter`) | Disabled (`false`) |
| **B** | `unified_multimodal` | `127.0.0.1:8101/v1` (`Qwen3-VL-4B-Instruct`) | `127.0.0.1:8101/v1` (`Qwen3-VL-4B-Instruct`) | Privacy-gated (`gemini` -> `openrouter`) | Disabled (`false`) |
| **C** | `local_reasoning_cloud_vision` | `127.0.0.1:8101/v1` (`Qwen3-4B-Instruct-2507`) | `gemini` -> `openrouter` (`gemini-2.5-flash`) | Privacy-gated | Disabled (`false`) |
| **D** | `cloud_only` | `openrouter/free` -> `gemini` | `gemini` -> `openrouter` | Enabled (no local start) | Disabled (`false`) |
| **E** | `strict_offline` | `127.0.0.1:8101/v1` (`Qwen3-4B-Instruct-2507`) | `127.0.0.1:8102/v1` (`Qwen3-VL-4B-Instruct`) | **Blocked** (`allow_cloud_fallback=false`) | Disabled (`false`) |

---

## 4. Documented PowerShell Operations

```powershell
cd c:\Users\kvred\projects\sam-model-runtime

# Inspect models & profiles
.\scripts\list-models.ps1
.\scripts\list-profiles.ps1

# Start recommended Unified Multimodal endpoint (Profile B: http://127.0.0.1:8101/v1)
.\scripts\start-model.ps1 -Role unified -Model qwen3-vl-4b-instruct-ov -CacheSizeGB 2

# OR start Separate Local endpoints (Profile A: 8101 reasoning + 8102 vision)
.\scripts\start-model.ps1 -Role reasoning -CacheSizeGB 1
.\scripts\start-model.ps1 -Role vision -CacheSizeGB 1

# Check live health, readiness, loaded models, and RAM
.\scripts\status.ps1

# Switch or restart model cleanly
.\scripts\switch-model.ps1 -Role reasoning -Model qwen3-vl-4b-instruct-ov
.\scripts\restart-model.ps1 -Role reasoning

# Clean stop (tracks only sam-model-runtime OVMS PIDs)
.\scripts\stop-model.ps1 -Role vision
.\scripts\stop-model.ps1 -Role all

# Verification & benchmarks
.\scripts\run-smoke-tests.ps1
.\scripts\run-benchmarks.ps1 -Suite all
```
