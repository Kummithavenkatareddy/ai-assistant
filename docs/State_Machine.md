# Assistant State Machine Specification

This document maps the state machine of the Buddy AI Assistant. It specifies each lifecycle state, transition trigger, guard condition, and event broadcast format.

---

## 1. State Machine Diagram

```mermaid
stateDiagram-v2
    [*] --> BOOTING : Process start
    BOOTING --> READY : Health checks pass
    BOOTING --> DEGRADED : Warnings detected
    BOOTING --> FAILED : Database/VAD load failure
    
    READY --> IDLE : WebSocket connected
    IDLE --> STARTUP_GREETING : WebSocket connected (first client)
    STARTUP_GREETING --> CONVERSATION_MODE_ACTIVE : Greeting playback done
    
    CONVERSATION_MODE_ACTIVE --> LISTENING : Audio VAD activity / Listen event
    IDLE --> LISTENING : Wake Word detected / manual check
    
    LISTENING --> TRANSCRIBING : Speech segment completed / phrase timeout
    TRANSCRIBING --> THINKING : Whisper returns transcript
    
    THINKING --> SPEAKING : CHAT classification response ready
    THINKING --> PLANNING : ACTION classification goal set
    
    PLANNING --> EXECUTING : Goal decomposition done
    EXECUTING --> SPEAKING : Status report speech enqueued
    SPEAKING --> EXECUTING : Task completes, loop next
    
    EXECUTING --> CONVERSATION_MODE_ACTIVE : Workflow complete (in Conversation Mode)
    EXECUTING --> IDLE : Workflow complete (outside Conversation Mode)
    
    CONVERSATION_MODE_ACTIVE --> IDLE : Inactivity timeout (300s)
    
    IDLE --> PROACTIVE_SUGGESTION : Attention threshold score exceeded
    PROACTIVE_SUGGESTION --> LISTENING : Proactive speech done (listens for 5s response)
    LISTENING --> CONVERSATION_MODE_ACTIVE : Suggestion accepted
    LISTENING --> IDLE : Suggestion dismissed / ignored timeout
```

---

## 2. State Dictionary

### `BOOTING`
* **Purpose**: System setup. Health checking processes.
* **Transition Out**:
  - `READY`: Database and VAD load successfully, minor API warnings allowed.
  - `FAILED`: Fatal database errors or packages missing.

### `STARTUP_GREETING`
* **Purpose**: Gathers initial system metrics and speaks greeting.
* **Transition Out**:
  - `CONVERSATION_MODE_ACTIVE` when TTS completes.

### `IDLE`
* **Purpose**: Background waiting. Streams microphone silently for wake word checking.
* **Transition Out**:
  - `LISTENING`: Wake word detected or manual listen request.
  - `PROACTIVE_SUGGESTION`: Battery, network, or attention checks match.

### `CONVERSATION_MODE_ACTIVE`
* **Purpose**: Continuous follow-up mode. Listens automatically without needing wake words.
* **Transition Out**:
  - `LISTENING`: Microphone activity detected.
  - `IDLE`: Inactivity timeout (`300s`).

### `LISTENING`
* **Purpose**: Capturing user utterance via PyAudio stream.
* **Transition Out**:
  - `TRANSCRIBING`: VAD silence detected or phrase limit (15s) exceeded.

### `TRANSCRIBING`
* **Purpose**: Runs Whisper STT on clean audio segment.
* **Transition Out**:
  - `THINKING`: Text successfully transcribed.
  - `IDLE` or `CONVERSATION_MODE_ACTIVE`: Empty transcription or failed fallback.

### `THINKING`
* **Purpose**: Categorizing text (`CHAT` vs `ACTION`) and matching regex commands.
* **Transition Out**:
  - `SPEAKING`: Routed to CHAT response.
  - `PLANNING`: Routed to ACTION goal planning.

### `PLANNING`
* **Purpose**: Decomposition of goals into tasks.
* **Transition Out**:
  - `EXECUTING`: Spawn execution thread.

### `EXECUTING`
* **Purpose**: Running subprocesses, browser actions, WhatsApp, or screen captures.
* **Transition Out**:
  - `SPEAKING`: Enqueueing status updates.
  - `CONVERSATION_MODE_ACTIVE` / `IDLE`: Task list completed.

### `SPEAKING`
* **Purpose**: Rendering audio output via SpeechWorker thread.
* **Transition Out**:
  - Enters previous routing context (`EXECUTING`, `IDLE`, or `CONVERSATION_MODE_ACTIVE`) when `completed_event` sets.

### `PROACTIVE_SUGGESTION`
* **Purpose**: Initiates suggestion speech and listens for feedback.
* **Transition Out**:
  - `LISTENING`: Triggers `listen_quick` for 5 seconds to catch positive/negative feedback.

---

## 3. Transition Guards & WebSocket Broadcasts

Every state transition is synchronized with the client by publishing payload events through the WebSocket connection:

```json
{
  "event": "THINKING",
  "data": {
    "text": "User command text",
    "source": "ollama | gemini | rule_engine"
  }
}
```

### Transition Timing Parameters

| Source State | Target State | Guard Conditions / Triggers | Timeout Limit |
| :--- | :--- | :--- | :--- |
| `IDLE` | `LISTENING` | Neural model score $\ge 0.5$ OR Google keyword match | Infinite |
| `LISTENING` | `TRANSCRIBING` | Consecutive silence $\ge 800\text{ ms}$ OR phrase limit reached | $15.0\text{ seconds}$ |
| `CONVERSATION` | `IDLE` | No user speech detected | $300.0\text{ seconds}$ |
| `PROACTIVE` | `LISTENING` | Cooldown expired AND score $>$ interruption threshold | $30.0\text{ seconds}$ |
| `EXECUTING` | `EXECUTING` | Successful single task execution | Retries: 1 retry |
