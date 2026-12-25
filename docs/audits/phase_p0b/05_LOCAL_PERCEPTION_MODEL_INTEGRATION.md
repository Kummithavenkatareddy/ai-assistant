# Phase P0-B — Local Perception Model Integration and Hardware Co-Residency

**Phase:** P0-B (`Continuous Local Visual Perception Foundation`)  
**Endpoint Architecture:** Independent `sam-model-runtime` Profile B OVMS (`http://127.0.0.1:8101/v1`, `Qwen3-VL-4B-Instruct` INT4, Intel Arc GPU)  

## 1. Zero Idle Inference & Gateway Integration

- `PerceptionService` **never** calls an LLM/VLM on capture ticks, heartbeats, or `ChangeGate` triggers (`0` automatic model calls verified during 15+ minutes of static/dynamic/browser tests and unit assertions).
- Explicit visual analysis flows strictly through `VisionManager.analyze_recent_observation()` ([core/vision_manager.py](file:///c:/Users/kvred/projects/ai-assistant/core/vision_manager.py#L490-L660)) -> `providers.llm.gateway.generate_vision(..., policy=RoutingPolicy.LOCAL_VISION_AGENT, allow_cloud_fallback=False, image_sensitivity="public")`.
- Any unpermitted/stale/sensitive frame fails closed cleanly before gateway invocation; offline local endpoints return a controlled `{available: False, status: "unavailable", reason: "local_vision_unavailable"}` dict without cloud escalation.
- Post-inference cancellation tokens or consent/session generation changes discard late model outputs cleanly.

## 2. Live Profile B Benchmark & Co-Residency Evidence

### A. Sustained Explicit VLM Queries During 4.0 FPS Active Capture (`task-1610`)
- **Configuration:** OVMS `Qwen3-VL-4B-Instruct` (`GPU`, `2 GB` KV cache, `http://127.0.0.1:8101/v1`), `PerceptionService` active at `4.0 FPS` (`3.859 FPS` achieved over `120.25s`, `464` capture attempts).
- **Explicit Visual Inference Results:** **8 / 8 queries succeeded** via `LOCAL_1` (`127.0.0.1:8101/v1`) with **mean latency `1,920.17 ms`** (cold query `4,183.5 ms`, subsequent warm queries `1,091.1 ms` – `1,541.1 ms`).
- **System headroom:** Minimum free system RAM **`11,901.3 MB`**, Python process peak RSS `104.61 MB`, GPU engine utilization `2.61%`, CPU mean `2.58%`, zero cloud egress calls.

### B. Full Stack Hardware Co-Residency Verification (`scratch/p0b_whisper_coresidency.json`)
Measured with **all four subsystems loaded and active concurrently** on this Intel Core Ultra 7 258V / 32 GB RAM host:
1. **OVMS Unified Profile B (`Qwen3-VL-4B-Instruct` INT4 on Intel Arc GPU):** Loaded in `4.76s` (`pid=24488`, OVMS RSS `3,372.8 MB`, leaving `11,763.4 MB` system RAM free prior to STT/TTS load).
2. **Kokoro TTS (`af_heart`, 54 voices, ONNX):** Loaded in `3.20s` (engine init `1.98s`), synthesized `"Perception system ready."` (`47,616` samples @ `24,000 Hz`) in **`0.691s`** pre-VLM and **`0.678s`** post-VLM.
3. **OpenVINO Whisper `large-v3` INT8 on Intel NPU (`cache_status=HIT`):** Loaded in **`7.95s`** (`7.77s` NPU cache init), transcribed Kokoro speech (`"Perception System Ready."`, `1.984s` audio) in **`1.21s`** first call (`RTF=0.61`) and **`0.65s`** (`RTF=0.33`) immediately after VLM + perception load.
4. **Active `PerceptionService` (`4.0 FPS` Win32 window capture):** `35/35` frames captured (`42.60 ms` mean capture, `0.506 ms` mean `ChangeGate`, `30` duplicates suppressed, `4` heartbeats, `64,370` ring bytes) while co-resident `VisionManager.analyze_recent_observation()` accurately identified `"SAM CoResidency Test"` window text in **`5.402s`**.
5. **Memory Envelope & Clean Recovery:** Python test host + Kokoro + Whisper NPU RSS reached `5,256.61 MB`, leaving **`4,237.2 MB` free system RAM** with all four active simultaneously; stopping OVMS cleanly reclaimed **`+5,821.4 MB`** (`15,316.9 MB` free).

*Operational Note:* Co-residency works within the 32 GB shared memory envelope (`4.24 GB` spare headroom), though first-time cold NPU Whisper compilation (`CACHE MISS`, not hit here since persistent cache was valid) requires generous startup timeouts and slightly tighter headroom during kernel compilation.
