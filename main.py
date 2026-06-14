"""
Main entry point for Buddy AI Assistant (Production Version).
"""

import sys
from logs.logger import logger
from services.assistant_manager import AssistantManager
from services.tray_service import TrayService

def main() -> None:
    logger.info("Initializing Buddy (Service Architecture)...")
    
    # 1. Initialize Core Manager
    assistant = AssistantManager()
    
    # 2. Start Assistant (Runs the listening loop in a background daemon thread)
    assistant.start()
    
    # 3. Start System Tray (Blocks the main thread, keeping the app alive)
    tray = TrayService(assistant)
    tray.start()
    
    logger.info("Buddy has fully shut down.")
    sys.exit(0)

if __name__ == "__main__":
    main()