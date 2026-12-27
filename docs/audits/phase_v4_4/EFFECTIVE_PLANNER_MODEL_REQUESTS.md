# Phase V4.4 — Effective Planner Model Requests (Live OVMS Capture)

**Captured via:** `scratch/run_v4_4_live_gates.py` (`requests.Session.post` spy) against **real** OVMS `http://127.0.0.1:8101/v1/chat/completions` (`Qwen3-VL-4B-Instruct`, Intel Arc GPU).

## 1. Root Cause Fixed

Previously, `PlannerAgent` logged `tools: 0, capabilities: 0` because:
1. `CapabilityRegistry` lacked `list_capabilities()`.
2. After adding `list_capabilities()`, both `capabilities/registry.py` and `agents/planner_agent.py` read `cap.app_id` instead of `ApplicationCapability.app_name` (`contracts/capability.py:50`).

## 2. Measured Registry & Tool Catalogue Grounding

- **`CapabilityRegistry.list_capabilities()` count:** `13`
  - `['spotify', 'whatsapp', 'chrome', 'word', 'notepad', 'calculator', 'vscode', 'cmd', 'powershell', 'file_explorer', 'paint', 'excel', 'powerpoint']`
- **`PlannerAgent.build_capability_catalogue()` count:** `13` (non-empty)
- **`PlannerAgent.build_tool_catalogue(goal="play naatu naatu on spotify")`:** `4`
  - `['spotify.play', 'spotify.search', 'spotify.select_result', 'spotify.shortcut']`

## 3. Actual Serialized HTTP Payload Reaching OVMS (`http://127.0.0.1:8101/v1/chat/completions`)

```json
{
  "url": "http://127.0.0.1:8101/v1/chat/completions",
  "model": "Qwen3-VL-4B-Instruct",
  "response_format": { "type": "json_object" },
  "roles": ["system", "user"],
  "sys_len": 10003,
  "user_len": 118,
  "user_has_tools": true,
  "has_capabilities": true,
  "sys_preview": "You are SAM's Planner Agent.\nYour objective is to decompose an accepted user task into a structured, dependency-aware execution proposal conforming strictly to PlanProposalContract.\n\nREQUIRED OUTPUT CONTRACT (PlanProposalContract, extra fields forbidden):\n- task_id (required string): Must match the provided Task ID.\n- ",
  "user_preview": "Decompose this goal into a structured execution plan: 'Find my AI assistant project and tell me the latest git commit'"
}
```

## 4. Real OVMS Structured Output (`PlanProposalContract`)

- **Latency:** `9,962.1 ms` (`provider=LOCAL_1`, `model=local:Qwen3-VL-4B-Instruct`, zero cloud fallback)
- **Plan ID:** `plan_v44_1`
- **Validated Steps:**
  1. `step_1` → `files.discover_project` (`{"query": "AI assistant"}`)
  2. `step_2` → `terminal.git_inspect` (`{"repo_path": "path/to/ai_assistant_project", "query_kind": "latest_commit"}`)

## 5. Security & Privacy Routing Check (WhatsApp Composition)

All `MessageFormatter.compose_outgoing_message()` requests used:
- `policy=RoutingPolicy.CONVERSATIONAL`
- `privacy_sensitive=True`
- `allow_cloud_fallback=False`
- `provider=LOCAL_CONVERSATION` (`local:Qwen3-VL-4B-Instruct`, `http://127.0.0.1:8101/v1/chat/completions`)
- Measured latencies: `179.55 ms` to `1,150.37 ms` (`fallback=None` on every call).
