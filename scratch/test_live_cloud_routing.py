import os
import sys
import time
from dotenv import load_dotenv

load_dotenv()

# Add project root to sys.path
sys.path.insert(0, os.path.abspath("."))

import ai
from logs.logger import logger

def test_live_chat():
    print("=== TEST 1: Direct generate_chat via CLOUD_AGENT ===")
    t0 = time.time()
    res1 = ai.generate_chat(
        prompt="Hello, what can you do?",
        policy="cloud_agent",
        temperature=0.3
    )
    t1 = time.time()
    print(f"Result 1 Provider: {res1.get('provider')}")
    print(f"Result 1 Model: {res1.get('model')}")
    print(f"Result 1 Latency: {res1.get('latency'):.4f}s (Wall time: {t1 - t0:.4f}s)")
    print(f"Result 1 Text Snippet: {res1.get('text', '')[:120]}...\n")

    print("=== TEST 2: Second generate_chat via CLOUD_AGENT ===")
    t0 = time.time()
    res2 = ai.generate_chat(
        prompt="Give me a one-sentence prompt for building a Python project",
        policy="cloud_agent",
        temperature=0.3
    )
    t1 = time.time()
    print(f"Result 2 Provider: {res2.get('provider')}")
    print(f"Result 2 Model: {res2.get('model')}")
    print(f"Result 2 Latency: {res2.get('latency'):.4f}s (Wall time: {t1 - t0:.4f}s)")
    print(f"Result 2 Text Snippet: {res2.get('text', '')[:120]}...\n")

    print("=== TEST 3: ConversationManager.process_message live test ===")
    from core.conversation_manager import get_conversation_manager
    cm = get_conversation_manager()
    t0 = time.time()
    cm_res = cm.process_message("Hello, what can you do?")
    t1 = time.time()
    print(f"CM Response Latency: {t1 - t0:.4f}s")
    print(f"CM Response Text Snippet: {cm_res[:120]}...\n")

if __name__ == "__main__":
    test_live_chat()
