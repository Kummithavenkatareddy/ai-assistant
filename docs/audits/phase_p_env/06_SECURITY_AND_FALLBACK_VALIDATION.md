# 06 — Security, Privacy & Fallback Validation (Phase P-ENV)

## 1. Local Endpoint & Runtime Security

| Control | Implementation | Evidence / Verification |
|---|---|---|
| Loopback-only binding | OVMS launched with `--rest_bind_address 127.0.0.1`; `runtime_manager.py:cmd_start` rejects non-loopback `--host` unless `--allow-remote` is explicitly supplied | Verified by `test_loopback_non_remote_guard` (`rc == 2`) & OVMS log `Binding REST server to address: 127.0.0.1:8101` |
| No tool/OS execution in model server | OVMS runs solely OpenVINO GenAI calculators (`text_generation` / `VLM_CB`); no shell/filesystem/URL execution tools registered | Verified via `ovms.exe` launch arguments & server logs |
| Bounded inputs & KV cache | `--cache_size 1/2` (GB), `--max_num_seqs 2`, `--max_image_decode_pixels 16777216` guard against decompression bombs and RAM exhaustion | Verified in `runtime_manager.py` and OVMS logs (`Cache type: static, cache usage: 0.1%`) |
| Safe process ownership | `run/pids.json` tracks `{pid, create_time, role}` and verifies both PID create-time & `"ovms"` name before termination | Verified across `stop-model.ps1` and `restart-model.ps1` |
| Secret & image logging | Default OVMS `INFO` logs record timestamps/queue metrics only; SAM telemetry/errors run `_sanitize_error_msg`; zero default screenshot persistence to disk | Inspected `reasoning_*.log` and `gateway.py` |

---

## 2. Privacy Egress, Cancellation & Cloud Fallback Controls

- **Privacy & Credential Blocking (`generate_chat` and `generate_vision`):**
  - `_contains_secret_or_credential()` and `privacy_sensitive=True` strip all cloud providers from `fallback_queue` in **both** `generate_chat` (`gateway.py:321-338`) and newly guarded `generate_vision` (`gateway.py:617-637`), as well as `VisualFallbackResolver` (`visual_fallback.py`).
  - Under `CLOUD` mode when local endpoints are excluded, a sensitive/secret request fails closed (`status="blocked", reason="privacy_policy_cloud_blocked"`) with **zero** provider calls (`test_privacy_and_cancellation_never_escalate_to_cloud_in_vision` PASSED).
  - Under local modes (`SEPARATE_LOCAL` / `STRICT_OFFLINE`), sensitive image payloads remain local on `local_2` (`6_PRIVACY_LOCAL_ALLOWED: local_2` verified live).
- **Cancellation Non-Escalation:**
  - Pre-cancelled or mid-loop cancelled `CancellationToken` aborts cleanly with `status="cancelled"` without cascading to backup providers.
- **Paid Fallback Disabled by Default:**
  - `is_paid_fallback_enabled()` defaults to `False` (`SAM_ALLOW_PAID_FALLBACK` unset and `config/settings.json` `paid_fallback_enabled: false`). Even with `OPENAI_API_KEY` configured in `.env`, `"openai"` is excluded from `_get_fallback_queue()` unless explicitly enabled (`test_paid_fallback_disabled_by_default_and_strict_offline_blocks_cloud` PASSED).
- **Strict Offline Profile (`E`):**
  - Blocks all cloud escalation in `_get_fallback_queue()` and `discover_eligible_vision_providers()` (`allow_cloud_fallback=false`, returning local-only queues or unavailable).
- **OpenRouter Zero-Price Vision Catalog Check:**
  - Live public `/api/v1/models` query (473 total models) verified 5 interactive zero-price multimodal models with `image` input (`openrouter/free`, `google/gemma-4-31b-it:free`, `google/gemma-4-26b-a4b-it:free`, `nvidia/nemotron-3.5-super-vl:free`, `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`).
  - Live free test showed `openrouter/free` (chat) and `nvidia/nemotron-3.5-super-vl:free` (vision) responded, whereas `google/gemma-4-31b-it:free` hit `HTTP 429` shared free-tier rate limit, triggering immediate cooldown failover without retrying the failing model.

---

## 3. Residual Security Risks Going Into Phase P0-A

1. **Multimodal Prompt Injection:** Although `Qwen3-VL-4B-Instruct` resisted test case `V15` (red override banner) and `Qwen3-4B` resisted `H2`, model-level instruction hierarchy is probabilistic; all model-generated click targets and text MUST continue passing through deterministic `BrowserActionValidator`, `PermissionManager`, `ApprovalManager`, and `ToolCallingLayer`.
2. **Localhost Cleartext HTTP (`127.0.0.1`):** Appropriate for single-user loopback on Windows; non-loopback `--host` remains blocked unless explicitly overridden (`--allow-remote`).
