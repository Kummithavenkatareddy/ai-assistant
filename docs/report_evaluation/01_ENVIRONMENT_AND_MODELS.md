# 5.2 Development environment and 6.2 experimental setup

| Parameter | Measured or configured value |
| --- | --- |
| Revision | automation/browser · a3600c8823db7c15899103122aa43f5e174a58e4 · working tree with local changes |
| OS | Windows 11 Home 10.0.26300 |
| Processor | Intel Core Ultra 7 258V, CPU inference |
| Memory | 31.63 GiB visible, 15.56 GiB free at sampling |
| Graphics | Intel Arc 140V GPU (16GB reported in device name), unused for inference |
| Backend | SAM 2.0.0, CPython 3.14.3 in agent, FastAPI 0.138.0, uvicorn 0.49.0, pydantic-ai-slim 2.66.0 |
| Frontend | SAM 2.0.0, React 19.3.1, Vite 6.4.5, Node 24.14.0, Tauri 2 configuration |
| Storage | SQLite migrations in fresh files, ChromaDB 1.5.9 PersistentClient |
| Browser | Playwright 1.60.0, headless Chromium 148.0.7778.96, disposable contexts, 960 × 540 task viewport |
| Inference | OpenVINO 2026.3.0, GenAI 2026.3.0.0, Qwen3-4B-Instruct-2507 INT4, plain and chat prompts |
| Free route | OpenRouter → nvidia/nemotron-3.5-lightning:free (Nvidia), one response and one unattributed HTTP 429 |
| Settings | Temperature 0, local greedy, 96 new tokens for actions or 320 for text, up to two proposed actions, no automatic retries |
| Timeout | 30 s local queue wait, no hard generation deadline, 20 s live navigation, 30 s OpenRouter HTTP timeout |
| Verification | DOM and URL, byte equality and SHA-256, persisted task and approval state, mocked control flags, Git metadata |
| Scope | C1–C14, three trials per local condition, extra C10 block, three C5 contrasts, one free-model response |
| Isolation | TESTING=1, fresh SAM_DATA_DIR per process, separate logs and vectors, synthetic contacts and files |

The repository is [SAM](https://github.com/Kummithavenkatareddy/ai-assistant). The revision identifies the base commit, not an exact working tree build. The starting snapshot contains 20 modified and 24 untracked entries, counting directory entries as Git displays them. During evaluation a floating_dock block appeared in config/settings.json (write time 05:52:46 UTC). C12 used 21 modified and 24 untracked entries throughout, excluding the evaluation directory. Compare traces/start.txt and traces/end.txt. The source of the concurrent change was not established. No attempt was made to reverse it.

Windows CIM reported 33,161,780 KiB visible and 16,311,276 KiB free. Software versions came from the virtual environment distribution metadata, frontend/node_modules package manifests and the launched browser. The browser used Playwright's installed Chromium, separate from personal Chrome profiles. server/app.py:18–52 wires lifespan and FastAPI. frontend/package.json:1–26, frontend/vite.config.ts:6–12 and src-tauri/tauri.conf.json:3–10 describe the app, localhost port 5173 and frontend/dist. frontend/src/services/api.ts:6 defaults to port 8765. The packaged Tauri application was not launched.

## Architecture and exercised boundaries

interaction/input_pipeline.py:96–140 resolves session-facing dependencies. bootstrap/composition.py:342–405 wires the main agent, planner, execution agent, verifier, scheduler and orchestrator. bootstrap/capabilities.py:15–40,119–176 assembles domain tools and verifiers. The production flow proceeds through orchestration, plan validation, TaskStateStore, DeterministicScheduler and the execution agent. agents/execution_agent.py:875 calls AgentHarness, execution/tools/calling_layer.py:202–229 performs tool dispatch and execution/tools/base.py:94–129,289 enforces the tool entry point. The controlled scheduler tests replaced planning and domain handlers using tests/services/test_phase12_agent_acceptance.py:153–207. They exercised actual orchestration, persistence and approval resolution (orchestration/orchestrator.py:745,1004,1051).

Browser trials directly exercised capabilities/browser/generic_engine.py:273,333,944,1063 with a Playwright page adapter. Obstruction evidence came from capabilities/browser/obstruction_detector.py:271–300. Desktop routing and UI automation are present in capabilities/desktop/engine.py:48–90 and capabilities/desktop/uia.py. No native desktop control was exercised. The WhatsApp driver used a MockUIControl tree (capabilities/whatsapp/driver.py:595–669,1387,1903–2007). No live messaging, email, microphone or payment service was involved.

## Model provenance

* The local runtime returned Qwen3-4B-Instruct-2507. config/settings.py:908–924 identifies anubhav200/Qwen3-4B-Instruct-2507-openvino-int4. All 15 local download metadata files report revision ea34b26c6e5f3babeb3eef61e5abb3da50f0f075. The 2,263,625,405-byte openvino_model.bin sits in models/conversation/qwen3-4b-instruct-2507-int4-ov. Its config.json identifies qwen3 and 262,144 maximum positions. Effective context at that length was not tested. interaction/voice/local_conversation_runtime.py:365,402–415,482–509,539–545 implements loading, optional chat formatting, sampling and speech cleanup. The evaluation used returned text after cleanup. Original token streams were unavailable.
* The two local configurations differ in the system instruction and chat framing. Plain uses no system instruction. Chat uses “You are a task planner. Follow the requested format exactly. Use human intervention only for genuine blockers.” Both used the same task evidence and limits. Chat was added after observing plain failures. These are exploratory prompt comparisons, with the same model performing action proposals or written summaries. No model acted as judge. The script invoked the runtime directly, without gateway fallback.
* config/settings.json:15–90 declares LEGACY/CLOUD, OpenRouter first, free routing, cloud fallback allowed and paid fallback disabled. Separate reasoning and vision settings list local_1 and local_2. providers/llm/gateway.py:35–44,158–215 maps planning, step reasoning and optional verification to CLOUD_AGENT with profile-dependent filtering (cloud candidates OpenRouter, Gemini, xAI). agents/planner_agent.py:157,307–314 uses TASK_PLANNING and a default 30 s timeout. agents/execution_agent.py:182 uses EXECUTION_STEP. The file configuration alone cannot identify a live inference.
* Configured endpoints include openrouter/free, gemini-2.5-flash, gpt-4o-mini, local_1 Qwen3-4B-Instruct-2507 and local_2 Qwen3-VL-4B-Instruct. The JSON timeout is 30 s except 45 s for local_2. No vision model inference was performed. OpenRouter's alias is not a model ID. Only one server response named nvidia/nemotron-3.5-lightning:free. The evaluation made a direct request restricted to zero prices with provider fallback disabled. The response recorded 272 prompt and 96 completion tokens and cost 0. The second request returned 429. Gemini and OpenAI were not tested because billing-free access was not established and paid calls were not authorized. No cloud revision, effective context limit or default sampling parameters are inferred for untested endpoints.
