# Provider & LLM Gateway Consolidation Report (`9R-C7`)

## 1. Architectural Fixes Completed

1. **Severed `orchestration/` -> `providers.llm.gemini_client` Dependency (`orchestration/planning/graph_builder.py`):**
   - `TaskGraphPlanner._plan_with_llm()` previously imported `from providers.llm.gemini_client import ask_gemini` and invoked `ask_gemini(prompt, system_instruction=system_prompt)` — which also had a latent `TypeError` bug (`ask_gemini` did not accept `system_instruction`).
   - Replaced with canonical `from providers.llm.gateway import generate_chat` (`provider="gemini"`), passing `system_instruction` and `temperature=0.1` cleanly.
2. **Decoupled `providers/llm/gemini_client.py` from Higher Layers:**
   - Removed imports of `services.assistant_manager`, `interaction/core.context.manager`, and `core.vision_manager` from `providers/llm/gemini_client.py`.
   - Added `register_gemini_context_builder(builder)` callback and explicit optional `context_text` / `system_instruction` parameters on `ask_gemini()`. `interaction/context/manager.py` registers `build_gemini_prompt_context` cleanly when loaded, keeping `providers/` free of upward dependencies.
3. **Retired Unused `core.llm_providers.ollama_client` Caller:**
   - Removed the unused `OllamaClient` instantiation inside `services/greeting_engine.py:__init__()` (`GreetingEngine.generate_greeting` already routed through `providers.llm.gateway.generate_chat`), leaving `0` production callers of `core/llm_providers/ollama_client.py`.
4. **Pooled HTTP Sessions & Resource Cleanup:**
   - Updated `providers/llm/ollama_provider.py` (`OllamaProvider`) and `providers/llm/adapters.py` (`OpenAICompatibleAdapter`) to use persistent `requests.Session()` instances (`self._session`) with explicit `.close()` methods instead of opening unpooled connections per call.
5. **Bounded Agent Capacity & Cancellation Isolation:**
   - Verified `agents/_concurrency.py:BoundedAgentCallRunner` recovers cleanly after provider timeout (`stale_timed_out_count` / `late_discarded_count`) without starving subsequent interactive calls.
