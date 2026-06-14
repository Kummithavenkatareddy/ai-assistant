# Buddy AI Assistant

Buddy is an advanced, modular AI Assistant designed to run locally on your machine. It features a service-oriented architecture providing voice interaction, wake-word detection, system automation, vision capabilities, and browser automation.

## Features

- **Voice Interaction:** Leverages `faster-whisper` for fast and accurate Speech-to-Text and `pyttsx3` for offline Text-to-Speech.
- **Wake Word Detection:** Always-listening mode using `openwakeword` to wake the assistant hands-free.
- **Generative AI Core:** Powered by Google's Gemini (`google-generativeai`) for intelligent natural language understanding and task planning.
- **System Automation:** Control applications, manage your system clipboard, and interact with the OS using `PyAutoGUI` and OS-level commands.
- **Terminal & OS Actions:** Capable of executing terminal commands and managing OS tasks via specialized action executors.
- **Vision Capabilities:** Uses computer vision and screen analysis for context-aware responses.
- **Browser Automation:** Web browsing and web scraping capabilities powered by `Playwright`.
- **System Tray Integration:** Runs quietly in the background as a daemon with a convenient system tray icon.
- **WhatsApp Integration:** Interact with WhatsApp.

## Project Structure

- `main.py`: The entry point for the production version of Buddy.
- `services/`: Core service managers (Assistant Manager, Tray Service, Speech Service, Wake Word Service).
- `actions/`: Specialized modules for executing system, app, vision, and terminal actions.
- `speech/` & `wakeword/`: Audio processing and listening loops.
- `browser/`: Web automation tools.
- `whatsapp/`: WhatsApp specific automation.

## Setup & Installation

1. **Clone the repository:**
   ```bash
   git clone <repo-url>
   cd ai-assistant
   ```

2. **Create a virtual environment (Optional but recommended):**
   ```bash
   python -m venv venv
   source venv/bin/activate  # On Windows: venv\Scripts\activate
   ```

3. **Install Dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

4. **Environment Variables:**
   Create a `.env` file in the root directory and configure your necessary API keys (such as `GOOGLE_API_KEY` for Gemini integration):
   ```env
   GOOGLE_API_KEY=your_gemini_api_key_here
   ```

5. **Playwright Setup:**
   Since this project uses Playwright, you may need to install the browser binaries:
   ```bash
   playwright install
   ```

## Usage

Start the assistant by running the main script:

```bash
python main.py
```

The assistant will initialize its core services and start listening for the wake word in the background. You can interact with it via voice or the system tray icon.