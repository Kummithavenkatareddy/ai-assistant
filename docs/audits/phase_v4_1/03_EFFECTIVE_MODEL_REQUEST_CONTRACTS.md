# Phase V4.1 — 03. Effective Model Request Contracts

## 1. Gateway Serialization Path Verified

```text
PydanticAI Agent (system_prompt + @agent.system_prompt + output_type)
  → SamGatewayModel.request(messages, model_settings, model_request_parameters)
  → _augment_system_with_output_schema() appends exact JSON Schema contract
  → providers.llm.gateway.generate_chat(system_instruction=..., prompt=..., response_format={"type": "json_object"})
  → LocalProvider → OpenAICompatibleAdapter.chat()
  → POST http://127.0.0.1:8101/v1/chat/completions
      messages: [
        {"role": "system", "content": "<role prompt + dynamic context + output schema>"},
        {"role": "user", "content": "<user utterance + any retry validation feedback>"}
      ]
      response_format: {"type": "json_object"}
```

## 2. Defects Fixed in `SamGatewayModel` (`providers/llm/pydantic_ai_adapter.py`)

1. **System instructions on `ModelRequest.instructions`:** PydanticAI v2.x may place `@agent.instructions` / system text on `msg.instructions` rather than `msg.parts`. `SamGatewayModel.request()` now reads both.
2. **Validation retry context preservation:** Previously dropped `RetryPromptPart` semantics and prior `ModelResponse` outputs on retries. Now formats `[SCHEMA VALIDATION RETRY FEEDBACK]` and `[PREVIOUS INVALID OUTPUT]` so Qwen3-VL-4B sees the exact validation error to fix.
3. **Structured JSON constraint:** Now passes `response_format={"type": "json_object"}` to `generate_chat()` whenever `model_request_parameters.output_tools` is populated.

## 3. Sanitized Effective Prompt Structure (Representative)

### MainAgent (`MAIN_AGENT_PROMPT_VERSION=1.1.0`)
- **System role:** Role boundary + 6 `IntentType` definitions explicitly separating general conceptual `CHAT` from live local-system/app-evidence `ACTIONABLE_TASK` (project/Git status, Spotify controls/info, WhatsApp read/send/reply).
- **Output contract:** `IntentDecisionContract` JSON (no extra keys, no execution authority).

### PlannerAgent (`PlanProposalContract`)
- **System role:** `PLANNER_SYSTEM_INSTRUCTION` + dynamic `Task ID`, `Session ID`, `Target Goal`, pruned `Registered Tool Catalogue` (with exact param types/required flags), `Available App Capabilities`, completed steps, and constraints.
- **Output contract:** Single JSON object matching `PlanProposalContract` (`steps[]` with unique `step_id`, `tool_name` strictly from registry, `tool_args`, `dependencies`, `expected_postconditions`).

### OVMS Profile B Compatibility & Serialized HTTP Proof
- Verified via `OpenAICompatibleAdapter.chat()` payload inspection (`scratch/verify_v41_owner_findings.py`):
  - `url`: `http://127.0.0.1:8101/v1/chat/completions`
  - `model`: `Qwen3-VL-4B-Instruct`
  - `roles`: `['system', 'user']` (`system_present=True`)
  - `response_format`: `{'type': 'json_object'}`
- MainAgent Layer 1.5 local semantic prompt now includes compact available capability names (`files.discover_project`, `terminal.git_inspect`, `terminal.execute`, `desktop.open_app`, `spotify.play`, `spotify.search`, `spotify.shortcut`, `whatsapp.search_contact`, `whatsapp.read_messages`, `whatsapp.send_message`).
- Uses structured JSON-object output + Pydantic validation (more reliable on local Qwen3-VL-4B INT4 than assuming native OpenAI function-calling).
- Zero secrets, auth tokens, raw private conversations, or hidden reasoning exposed in logs.
