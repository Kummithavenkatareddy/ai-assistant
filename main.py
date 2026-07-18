"""
Main entry point for Buddy AI Assistant (Production Version).
"""

import os
from dotenv import load_dotenv
load_dotenv()

import sys
from logs.logger import logger
from services.assistant_manager import AssistantManager
from services.tray_service import TrayService

def main() -> None:
    logger.info("Initializing Buddy (Service Architecture)...")
    
    # 1. Import Singleton Core Manager from WS Server
    from ws.server import assistant
    
    # 2. Start core services immediately on application launch
    assistant.start()
    
    # 2.5 Start WebSocket Web Server (FastAPI + uvicorn)
    enable_frontend = os.getenv("ENABLE_FRONTEND", "true").lower().strip() != "false"
    if enable_frontend:
        import uvicorn
        import threading
        
        def run_server():
            logger.info("[Main] Launching FastAPI server on port 8000...")
            try:
                uvicorn.run("ws.server:app", host="0.0.0.0", port=8000, log_level="warning")
            except Exception as e:
                logger.error(f"[Main] FastAPI server encountered an error: {e}")
            
        server_thread = threading.Thread(target=run_server, daemon=True, name="UvicornServerThread")
        server_thread.start()
    else:
        logger.info("[Main] Frontend is disabled (ENABLE_FRONTEND=false). Running in standalone terminal mode.")
        print("\n------------------------------------")
        print("Buddy AI Assistant")
        print("Ready.")
        if os.getenv("CONTINUOUS_LISTEN", "false").lower().strip() == "true":
            print("Listening continuously for commands...")
        else:
            print('Say "Buddy" to begin...')
        print("------------------------------------\n")
    
    # 3. Start System Tray (Blocks the main thread, keeping the app alive)
    tray = TrayService(assistant)
    tray.start()

    
    logger.info("Buddy has fully shut down.")
    sys.exit(0)

if __name__ == "__main__":
    main()