# Sam — Windows Desktop AI Assistant

**Sam** is a production Windows desktop AI agent and assistant application. It provides hands-free voice interaction, intelligent conversation sessions, Windows desktop automation, and multi-tier LLM orchestration through API endpoints.

---

## Architecture Overview

Local LLM model inference is completely **external** to this repository. Sam does not store, load, or execute local LLM model weights directly in-process.

```
┌────────────────────────────────────────────────────────┐
│                   SAM WINDOWS AGENT                    │
│                                                        │
│  • Voice Input & AudioInputRuntime                     │
│  • Wake-Word Detection ("hey sam")                     │
│  • Intentional Speech Gate & VAD                       │
│  • Multi-Turn ConversationSession                      │
│  • Speech-to-Text (Faster-Whisper / Sarvam)            │
│  • Text-to-Speech (Kokoro ONNX / Sarvam)               │
│  • Windows Desktop Automation (UIA, PyAutoGUI, CDP)    │
│  • Security & Permission Engine                        │
│  • Short-term & Episodic Memory                        │
│  • Desktop Control Center GUI (PySide6)                │
│                                                        │
│                  AI Gateway & Router                   │
│                   Provider Registry                    │
└──────────────────────────┬─────────────────────────────┘
                           │ HTTP / REST APIs
                           ▼
          ┌───────────────────────────────────┐
          │      External AI Providers        │
          │                                   │
          │  • OpenRouter (Cloud Gateway)     │
          │  • Google Gemini (Cloud API)      │
          │  • Local AI Server (HTTP Endpoint)│
          └───────────────────────────────────┘
                           │
                           ▼
          ┌───────────────────────────────────┐
          │  External Local AI Server (Local) │
          │  (e.g., http://127.0.0.1:8000/v1) │
          │                                   │
          │  • Manages Qwen model weights     │
          │  • Manages GPU/NPU/CPU allocation │
          │  • Serves OpenAI-compatible API   │
          └───────────────────────────────────┘
```

---

## Key Features

- **Voice Pipeline & Session Runtime:** Dedicated microphone ownership with `AudioInputRuntime`, VAD with Silero, wake-word detection for `"hey sam"`, and continuous multi-turn conversation without repeating the wake word.
- **Intentional Speech Filter:** Two-tier phonetic and acoustic filter that discards casual ambient speech while capturing intended commands and addressing.
- **LLM Gateway & Provider Registry:** Abstracted HTTP client supporting OpenRouter, Gemini, and external local inference servers with automatic fallback, health checks, and parallel query execution.
- **Desktop Automation:** Windows UI Automation (UIA), keyboard/mouse input, app launching, WhatsApp desktop interaction, and Chrome DevTools Protocol (CDP) browser automation.
- **Deterministic Permission Guard:** Risk evaluation policies requiring user confirmation for sensitive operations (messages, deletions, shell commands).
- **Control Center GUI:** Modern PySide6 desktop interface with live audio waveform visualization, system telemetry (CPU/RAM/GPU), activity logs, and real-time state synchronization.

---

## Getting Started

### 1. Prerequisites
- Windows 10/11 (64-bit)
- Python 3.10+ (tested with Python 3.14)
- PortAudio / C++ Build Tools (for PyAudioWPatch)

### 2. Environment Setup
```powershell
# Clone the repository
git clone <repo-url>
cd ai-assistant

# Activate virtual environment
.\agent\Scripts\activate

# Install dependencies
pip install -r requirements.txt
```

### 3. Configure `.env`
Copy `.env.example` to `.env` and configure your API keys and endpoints:
```powershell
cp .env.example .env
```

```env
# Cloud Providers
OPENROUTER_API_KEY=your_openrouter_key
GEMINI_API_KEY=your_gemini_key
SARVAM_API_KEY=your_sarvam_key

# External Local AI Inference Server (OpenAI-compatible)
LOCAL_LLM_ENDPOINT=http://127.0.0.1:8000/v1
LOCAL_LLM_MODEL=Qwen3-1.7B-int4-ov
```

### 4. Running Sam
```powershell
# Run the Desktop Control Center GUI
python main.py

# Or run headless (console only)
python main.py --headless
```

---

## Running Tests
Run the comprehensive test suite:
```powershell
pytest
```
Or run specific subsystems:
```powershell
# AI Gateway & External Endpoint tests
pytest tests/test_external_local_endpoint.py tests/test_ai_gateway.py

# Voice pipeline & conversation tests
pytest tests/test_selectable_voice_pipeline.py tests/test_intentional_speech_gate.py tests/test_live_conversation_session.py

# UI synchronization tests
pytest tests/test_ui_mic_sync.py tests/test_ui_settings.py
```