# Future Roadmap & Architectural Improvements

This document lists future improvements, security checkpoints, and structural code refactoring recommendations for the Buddy AI Assistant.

---

## 1. Face Recognition Integration Checkpoints

Future authentication and presence verification checkpoints will be integrated as follows, without modifying any active code:

```mermaid
flowchart TD
    Start[System Boot] --> A{Face Detection Check}
    A -->|Present & Verified| B[Unlock Assistant & Play Greeting]
    A -->|Not Present / Unknown| C[State = LOCKED / Wait for Face]
    
    B --> D[Continuous Session Running]
    
    D --> E{User Presence Checker}
    E -->|User Leaves Screen| F[Pause Proactive Engine suggestions]
    E -->|User Returns| G[Resume Proactive Engine checks]
    
    D --> H{Dangerous Intent Triggered}
    H -->|Verify User Identity| I{Facial Verification Match}
    I -->|Match Success| J[Execute Dangerous Action]
    I -->|Match Fail| K[Block Action & Speak Alert]
```

### Authentication Checkpoints

#### 1. Session Unlock (Startup)
* **Location**: [services/assistant_manager.py](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/services/assistant_manager.py) inside `_run_startup_greeting()`.
* **Flow**: Before generating the dynamic greeting, the system will trigger a one-shot webcam frame analysis to verify Reddy. If verification fails, the assistant enters a `LOCKED` state, blocking all voice pipelines and WebSocket endpoints until verified.

#### 2. Presence-Aware Suggestions
* **Location**: [core/proactive_engine.py](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/core/proactive_engine.py) inside `_evaluate_observations()`.
* **Flow**: The polling thread checks user presence before running LLM proactivity checks. If the user has left the screen for more than 60 seconds, proactive suggestion routines are paused, preventing Buddy from speaking into an empty room.

#### 3. Voice Command Authorization (Dangerous Actions)
* **Location**: [services/action_executor.py](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/services/action_executor.py) inside `execute()`.
* **Flow**: For dangerous actions (e.g. running terminal commands or sending WhatsApp messages), the confirmation prompt is coupled with a facial match. The command executes only if both the voice affirmation ("yes") and the user's face match.

---

## 2. Code Quality & Architectural Debts

An audit of the codebase reveals several critical code quality issues that must be addressed:

### 1. Unreachable Workflow Execution in `AssistantManager`
* **Debt**: Inside `services/assistant_manager.py` in `_process_text_pipeline_impl()`, the system intercepts classification results early:
```python
if conv_res["classification"] == "CHAT":
    # Speak and return
    return
if conv_res["classification"] == "ACTION":
    # Route to ExecutiveAgent and return
    return
```
Because classification is always either `CHAT` or `ACTION`, the remaining ~100 lines of code (compiling workflows, fast-path intent matching, and running `execute_workflow`) are **completely unreachable**.
* **Impact**: Fast-path direct intent execution (skipping LLM calls) is disabled in the main loop. Every action is forced to run through the `ExecutiveAgent` LLM planning query.
* **Refactoring Plan**: Refactor `ConversationManager` to allow a third classification status (`DIRECT`) for matched intents, allowing the loop to jump straight to the fast-path bypass executor.

### 2. Circular Module Dependencies
* **Debt**: Circular imports exist between intent router, planner, and Gemini client:
  - `core/llm_router.py` imports `RuleEngine` and `ask_gemini`.
  - `brain/planner.py` imports `route_intent`.
  - `brain/gemini_client.py` imports `_get_conversation_context` from `core.llm_router`.
* **Impact**: Can lead to initial package load failures if import orders change.
* **Refactoring Plan**: Abstract the shared context methods (like `_get_conversation_context` and `_get_working_memory_context`) into a standalone stateless module (e.g., `core/context_assembler.py`), removing circular imports.

### 3. Redundant Proactive Suggestions Engines
* **Debt**: The codebase contains duplicate engines: `core/proactive_engine.py` and `services/proactive_suggestion_engine.py`.
* **Impact**: `services/proactive_suggestion_engine.py` is dead code, but the active proactive test suite tests it instead of the live engine.
* **Refactoring Plan**: Delete `services/proactive_suggestion_engine.py` and update the proactive tests to target `core/proactive_engine.py`.

### 4. Blocking Pyttsx3 Calls on Observation Thread
* **Debt**: In `core/proactive_engine.py`, `_speak_initiative` blocks the calling thread on `completed_event.wait()`.
* **Impact**: Blocks the observation polling thread for the duration of the spoken statement.
* **Refactoring Plan**: Speak proactive statements asynchronously without blocking the loop, utilizing non-blocking callbacks to track when speaking finishes.
