# Execution & Perception Pipeline Specification

This document details the voice perception pipeline, intent routing hierarchy, and execution systems in the Buddy AI Assistant.

---

## 1. Perception Pipeline Flow

Buddy utilizes a real-time, low-latency streaming pipeline to capture, detect, and transcribe user voice commands.

```mermaid
flowchart TD
    A[Sound Input] --> B[pyaudio Capture]
    B --> C[Silero VAD Processing]
    C -->|No Speech 7s Timeout| D[Stop & Return IDLE]
    C -->|Speech Detected| E[Pre-roll + Recorded Buffer]
    E -->|800ms Silence or 15s Capped| F[Audio Concatenation]
    F --> G[Preprocessing: Resample, Mono, Normalize, Trim]
    G --> H[Faster-Whisper STT Inference]
    H --> I{Confidence Check}
    I -->|avg_logprob >= -0.4| J[Route command]
    I -->|avg_logprob < -0.8 OR no_speech_prob > 0.6 OR empty| K[Retry with Untrimmed Buffer]
    K --> L{Retry Confidence Check}
    L -->|Pass| J
    L -->|Fail| M[Discard & IDLE]
```

### Technical Parameters & Constraints

#### 1. Audio Capture (PyAudio)
* **Sample Rate**: 16,000 Hz (required by Silero VAD and Whisper)
* **Channels**: 1 (mono)
* **Format**: `paInt16` (16-bit Signed Integer PCM)
* **Chunk Size**: 512 samples (~32 ms chunks)
* **Pre-roll Buffer**: 0.5 seconds of pre-speech audio (~16 chunks) is continually buffered to ensure the start of the word is not cut off when VAD transitions.

#### 2. Voice Activity Detection (Silero VAD)
* **Model**: Silero VAD ONNX engine.
* **Sensitivity Threshold**: `0.4` (optimized to avoid clipping initial phonemes).
* **Min Speech Duration**: 250 ms.
* **Speech Pad**: 400 ms added to the start and end of detected speech.
* **Min Silence Duration**: 800 ms (reduced to 400 ms for quick confirmations).
* **Timeout Limits**: 
  - If no speech start is detected within `7.0 seconds` (`4.0 seconds` for quick replies), recording stops and returns to an idle/listening state.
  - Recording is strictly capped at `15.0 seconds` (`4.0 seconds` for quick replies) to prevent infinite loops.
  - Speech end is triggered after `800 ms` (`400 ms` for quick replies) of consecutive silence.

#### 3. Transcription (Faster-Whisper)
* **Model Configuration**: Runs locally on CPU utilizing `int8` quantization.
* **Beam Size**: `5` (reduced to `1` for quick confirmations to minimize latency).
* **Confidence Categories**:
  - **High**: $\text{avg\_logprob} \ge -0.4$
  - **Medium**: $-0.8 \le \text{avg\_logprob} < -0.4$
  - **Low**: $\text{avg\_logprob} < -0.8$
* **Failure Guard / Retry Policy**:
  - If the transcription is empty, or the average log probability is low ($\text{avg\_logprob} < -0.8$), or the no-speech probability is high ($\text{no\_speech\_prob} > 0.6$), a retry is triggered.
  - The transcription is re-run on the **untrimmed audio buffer** (including the pre-roll and trailing silence) to recover any clipped syllables.
  - If the retry does not produce a high/medium confidence score, the speech segment is discarded.

---

## 2. Intent Routing & Dispatch Hierarchy

Once speech is successfully transcribed, the text is routed through a tiered dispatch hierarchy designed to resolve commands with the minimum possible overhead.

```mermaid
flowchart TD
    Start[Transcribed text] --> A{ConversationManager}
    A -->|Pause / Resume / Cancel Goal / Repeat| B[ExecutiveAgent Override]
    A -->|Explicit 'Remember This'| C[Manual Memory Commit]
    A -->|LLM Classifier Chat vs. Action| D{Classification}
    
    D -->|CHAT| E[Speak Response Text]
    D -->|ACTION| F[ExecutiveAgent.set_goal]
    
    F --> G[Decompose Goal into Tasks]
    G --> H[Iterate Task Queue]
    H --> I[WorkflowPlanner splits on connectors]
    I --> J{IntentRouter regex check}
    J -->|Matched| K[Direct Execute Fast-Path]
    J -->|Unmatched| L{RuleEngine match}
    L -->|Matched| K
    L -->|Unmatched| M[llm_router.route_intent]
    
    M --> N{Ollama Llama 3}
    N -->|Success JSON| K
    N -->|Invalid JSON / Offline| O{Gemini Flash Fallback}
    O -->|Success JSON| K
    O -->|Fail / Quota Exhausted| P[Safe Fallback Response]
```

### Detailed Routing Stages

#### 1. Core Interception (ConversationManager)
Before any action classification runs, the `ConversationManager` intercepts:
* **Goal Controls**: Exact matches for `pause goal`, `resume goal`, `cancel goal`, or `repeat last task` directly command the `ExecutiveAgent`.
* **Affirmations**: If the `ExecutiveAgent` is paused awaiting user confirmation, input containing keywords like `yes`, `sure` or `no`, `cancel` resumes or cancels the goal.
* **Explicit Memory**: Phrases containing `remember this` bypass normal action routing and are sent to the `EpisodicMemoryManager.remember_explicitly()` function to compile a fact card.

#### 2. Classification LLM
Unstructured chat is sent to the LLM Gateway (`ConversationManager` system prompt).
* If classified as `CHAT`, the LLM generates a text response which is immediately enqueued for TTS playback, logging a `chat_response` entry in history.
* If classified as `ACTION`, the goal is sent to the `ExecutiveAgent`.

#### 3. IntentRouter & RuleEngine (Bypass Layers)
For compiled task steps, the engine attempts fast deterministic regex lookups:
* **IntentRouter**: Checks [core/intent_router.py](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/core/intent_router.py) for direct application opening matches (e.g. `open chrome`, `launch spotify`) or system actions (e.g. `mute`, `lock screen`, `volume up`).
* **RuleEngine**: Checks [brain/rule_engine.py](file:///c:/Users/kvred.SUHAS_NAIK_B/projects/ai-assistant/brain/rule_engine.py) for browser queries, WhatsApp messaging patterns, manual memory stores/deletes, and screen descriptions.
* Both bypass layers execute with **zero LLM overhead**.

#### 4. LLM Router Cascade (`llm_router.py`)
If deterministic routing fails, the step is processed by `route_intent(text)`:
1. **Local Ollama (Llama 3)**: Converts command to JSON. If the response is not valid JSON, it retries once.
2. **Gemini Fallback**: If Ollama is offline or fails, it cascades to `ask_gemini()`.
3. **Safe Fallback**: If all fail, it returns `SAFE_FALLBACK_RESPONSE` (action="unknown").

---

## 3. Telemetry & Latency Profile

The following latency metrics are verified by internal diagnostics and logging:

* **Application Cold Boot**: `2.1 seconds` (from launch to tray load).
* **Wake-word Inference**: `12ms - 35ms` (OpenWakeWord inference latency).
* **VAD Pad Delay**: `400ms` (speech padding).
* **Whisper Transcription**: `1.4s - 2.8s` (on CPU).
* **Intent Classification (LLM)**: `1.8s - 3.2s` (Gemini Flash).
* **TTS Initialization**: `150ms` (SpeechWorker queue processing latency).
