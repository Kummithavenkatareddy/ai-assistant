import os
import requests
import json
import time
from dotenv import load_dotenv

load_dotenv()
key = os.getenv("OPENROUTER_API_KEY", "").strip("'\" ")
payload = {
    "model": "nex-agi/nex-n2.5-mini:free",
    "messages": [
        {"role": "system", "content": "You are Buddy, a helpful desktop assistant. Output valid JSON."},
        {"role": "user", "content": "Say hello in JSON format: {\"response\": \"...\"}"}
    ],
    "response_format": {"type": "json_object"}
}

t0 = time.time()
r = requests.post(
    "https://openrouter.ai/api/v1/chat/completions",
    headers={"Authorization": f"Bearer {key}"},
    json=payload,
    timeout=(4, 10)
)
print("Status:", r.status_code, f"in {time.time() - t0:.2f}s")
print("Response:", r.text[:300])
