# Phase 11B & 11C — System 1 Evaluation and Adaptive Model Routing Report

**Date:** 2026-12-04  
**Evaluated Hardware:** `31.63 GiB` total RAM (`~12.39 GiB` available), `8` CPU cores, OpenVINO `NPU` (`whisper-large-v3-int8`) & `GPU` (`Qwen3-4B-Instruct-2507-int4-ov`), CPU PyTorch (`convaiinnovations/laya`).  
*(Note: 16 GB RAM envelope is NOT certified on this 32 GB development machine without testing under a real 16 GB cap or physical 16 GB host.)*

---

## 1. Benchmark Dataset Specification (`sam_phase11_system1_eval_v1`)

To prevent circular testing or training-rule leakage, an immutable 68-utterance evaluation suite (`n=68`) was constructed covering five operational classes with contextual flags (`active_task`, `pending_interaction`):

- **Dataset ID:** `sam_phase11_system1_eval_v1`
- **SHA-256:** `a236d10ee52035a784d3402a02fd751a0623343612ab55eba1a257ffc557e4e3`
- **Class Distribution (`n=68`):**
  - `CHAT`: `18` samples (greetings, social remarks, conceptual questions referencing apps/systems, discourse-prefixed queries)
  - `TASK`: `18` samples (desktop launches, Spotify/WhatsApp/browser actions, incomplete requests vs explicit multi-parameter tasks, contextual task modifications)
  - `TASK_CONTROL`: `12` samples (cancel/stop, pause/resume/continue, status inquiries, mute/unmute mic, pending confirmation responses)
  - `CLARIFICATION`: `10` samples (ambiguous pronouns like `"fix it"`, missing target parameters, underspecified requests requiring disambiguation)
  - `IGNORE`: `10` samples (filler words, `"uh"`, `"hmm"`, single-word noise, fragments)

---

## 2. Forensic Calibration Analysis of `convaiinnovations/laya`

Inspection and direct execution of shipped calibration artifacts in `rl_agent_config.json` via [laya_classifier.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/routing/laya_classifier.py) confirmed an empirical probability-scaling defect:

- Engine bounds declare `TEMP_MIN = 0.5`, `TEMP_MAX = 5.0`.
- However, shipped `temperature_by_options["choice:11+"] = 0.10058280825614929` (well below `0.5`), while 5-option classification (`choice:3-5`) uses `T = 1.7601518630981445`.
- On a controlled forward pass:
  - 11+ option softmax unscaled `max_p = 0.3063` is artificially inflated by `T = 0.1006` to **`0.9815`**.
  - 5-option classification (`choice:3-5`) compresses `max_p = 0.3902` down to **`0.3034`**, forcing **`94.12%` abstention** at threshold `0.60`.
- Running the counterfactual unscaled inference (`T = 1.0`) leaves classification decisions unchanged (**Accuracy `58.82%`, Macro-F1 `0.4560`, False-Conversational `23.33%`**) while reducing ECE from `0.2189` to `0.1013` and NLL from `1.2379` to `1.1146`. Thus Laya's underlying accuracy limit on SAM voice intents is structural rather than merely a calibration artifact.

---

## 3. Empirical Model & Pipeline Benchmark Results (`n = 68`)

| System Variant | Device / Tier | Accuracy | Macro-F1 | ECE (10-bin) | NLL | False-Actionable | False-Conv. | Abstention | Mean Lat (ms) | p95 Lat (ms) | Cold Load (s) | RSS Delta (MB) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **L1 Deterministic (Overall)** | CPU Tier 1 | `61.76%` | `0.5700` | `0.1066` | `0.9542` | `2.00%` | `43.33%` | `54.41%` | `4.97` | `8.40` | `—` | `~0` |
| *L1 Covered Subset (`31/68 = 45.59%`)* | *CPU Tier 1* | *`96.77%`* | *`0.7846`* | *`0.0242`* | *`0.1479`* | *`4.00%`* | *`0.00%`* | *`0.00%`* | *`1.63`* | *`4.22`* | *`—`* | *`—`* |
| **Laya Shipped (`rl_agent_config`)** | CPU PyTorch | `58.82%` | `0.4560` | `0.2189` | `1.2379` | `8.00%` | `23.33%` | **`94.12%`** | `408.23` | `490.54` | `27.45` | **`+6,973.9`** |
| **Laya Counterfactual (`T = 1.0`)** | CPU PyTorch | `58.82%` | `0.4560` | `0.1013` | `1.1146` | `8.00%` | `23.33%` | `77.94%` | `406.92` | `488.04` | `27.45` | `+6,973.9` |
| **Qwen3-4B Zero-Shot Standalone** | GPU INT4 OV | `76.47%` | `0.7718` | `0.2063` | `1.1461` | `6.00%` | `0.00%` | `0.00%` | `545.09` | `624.07` | `8.11` | `+2,424.0` |
| **Phase 11B Hybrid (`L1 + Qwen3` Baseline)** | Tier 1 + GPU | `82.35%` | `0.8230` | `0.1551` | `0.8417` | `8.00%` | `0.00%` | `0.00%` | `299.95` | `624.07` | `8.11` | `+2,424.0` |
| **Phase 11C Tuned (`L1 + L2_LOCAL_SEMANTIC`)** | **Tier 1 + GPU** | **`88.24%`** | **`0.8796`** | `0.1119` | `0.9756` | `8.00%` | **`0.00%`** | **`0.00%`** | **`296.74`** | `667.79` | **`5.77`** | `+2,424.0` |

### Phase 11C Per-Class Breakdown (`L1 + L2_LOCAL_SEMANTIC`, `n=68`)

- **`CHAT` (`18`):** Precision `1.0000`, Recall `0.7778`, F1 `0.8750` (4 non-obvious chat utterances mapped to `CLARIFICATION`, `0` misclassified as actionable `TASK`).
- **`TASK` (`18`):** Precision `0.8182`, Recall **`1.0000`**, F1 `0.9000` (`18/18` tasks captured locally without missed actions).
- **`TASK_CONTROL` (`12`):** Precision `1.0000`, Recall `0.9167`, F1 `0.9565`.
- **`CLARIFICATION` (`10`):** Precision `0.6364`, Recall `0.7000`, F1 `0.6667`.
- **`IGNORE` (`10`):** Precision `1.0000`, Recall `1.0000`, F1 `1.0000`.
- **Tier Distribution in Phase 11C Evaluation:** `L1_DETERMINISTIC = 31 (45.6%)`, `L2_LOCAL_SEMANTIC = 37 (54.4%)`, `ESCALATE_CLOUD = 0 (0.0%)`.

### Architectural Decision on Laya
**Keep `laya_enabled_in_live_voice = false`.** Loading PyTorch fp32 `convaiinnovations/laya` consumes **`+6,973.9 MB` RAM** (`27.45s` cold load), produces **`58.82%` accuracy** (`0.4560` Macro-F1) with **`23.33%` missed actionable commands** and **`94.12%` abstention**, and offers no latency advantage (`408 ms`) over OpenVINO INT4 `Qwen3-4B-Instruct-2507` on iGPU (`+2,424 MB` RSS already resident for local conversation, `88.24%` hybrid accuracy, `0.00%` false-conversational misses).

---

## 4. Phase 11C Adaptive Routing & Runtime Optimizations

1. **Tiered Adaptive Intent Cascade ([main_agent.py](file:///c:/Users/kvred/projects/ai-assistant/agents/main_agent.py)):**
   - **Tier 1 (`L1_DETERMINISTIC`):** Zero-inference sub-5ms patterns for trusted mic controls, task controls, greetings, knowledge queries, explicit app/media commands, and active-task modifications.
   - **Tier 1.5 (`L2_LOCAL_SEMANTIC`):** Executes conditional classification on already-resident `Qwen3-4B-Instruct-2507` (`temp=0.0`, `max_new_tokens=40`, priority `0` interactive queue). During real-GPU benchmarking, we caught and fixed an OpenVINO BPE underscore-elision edge case (`"intenttype"`, `"ACTIONABLETASK"`, `"CLARIFICATIONREQUIRED"`) plus compact schema truncation so local JSON parses reliably on real weights without cloud escalation.
   - **Tier 2 (`L2_MODEL` Cloud Escalation) -> `FALLBACK`:** Triggers when local semantic runtime is absent or returns confidence `< local_routing_confidence`, failing safely to rule fallback on timeout/cancellation.

2. **Role-Based Gateway Routing & Privacy Boundary ([gateway.py](file:///c:/Users/kvred/projects/ai-assistant/providers/llm/gateway.py)):**
   - Added `RoutingRole` (`INTENT_ROUTING`, `CONVERSATIONAL_CHAT`, `TASK_PLANNING`, `TASK_EXECUTION`, `VERIFICATION`, `SUMMARIZATION`) and `resolve_policy_for_role(role, privacy_sensitive=False)`.
   - Enforced fail-closed privacy guard: when `privacy_sensitive=True` or `allow_cloud_fallback=False`, requests stay restricted to `RoutingPolicy.CONVERSATIONAL` (local) rather than spilling sensitive user context to external cloud APIs.

3. **Streaming Telemetry Fix ([local_conversation_provider.py](file:///c:/Users/kvred/projects/ai-assistant/providers/llm/local_conversation_provider.py)):**
   - Fixed false `provider_chat_is_non_streaming` unavailability reporting by wrapping streaming chunk callbacks when `request_id` is supplied to fire `mark(request_id, "MODEL_FIRST_TOKEN")` and set `"streamed": True` accurately (`MODEL_TTFT = 219.4 ms` verified warm on Phase 11E streaming evaluation), while preserving direct raw callback identity when `request_id` is omitted.

4. **HTTP Connection Pooling & Lifecycle Shutdown ([openrouter_provider.py](file:///c:/Users/kvred/projects/ai-assistant/providers/llm/openrouter_provider.py), [factory.py](file:///c:/Users/kvred/projects/ai-assistant/providers/llm/factory.py)):**
   - Replaced stateless per-request `requests.post(...)` TCP/TLS handshakes with a thread-safe pooled `requests.Session` (`HTTPAdapter(pool_connections=4, pool_maxsize=8)`), closed cleanly via `close_provider_sessions()` during `bootstrap/lifecycle.py:shutdown()`, while preserving monkeypatch compatibility on `providers.llm.openrouter_provider.requests.post`.

5. **Voice-Aware Response Conciseness Policy ([manager.py](file:///c:/Users/kvred/projects/ai-assistant/interaction/context/manager.py)):**
   - Voice `CHAT` interactions default to `response_style = "voice_concise"` (`1–3` spoken sentences, no markdown clutter) unless the user requests `"in detail"` / `"step by step"` / `"deep dive"` (`voice_detailed`). Confirmed in Phase 11E live GPU streaming: concise turn emitted **`222 chars`** vs detailed follow-up **`1,258 chars`**.
