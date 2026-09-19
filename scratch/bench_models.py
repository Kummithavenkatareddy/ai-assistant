import os
import requests
import time
from dotenv import load_dotenv

load_dotenv()
key = os.getenv("OPENROUTER_API_KEY", "").strip("'\" ")
models = [
    "liquid/lfm-2.5-2.6b:free",
    "nex-agi/nex-n2.5-mini:free",
    "nex-agi/nex-n2.5-pro:free",
    "google/gemma-4-26b-a4b-it:free",
    "google/gemma-4-31b-it:free",
    "nvidia/nemotron-3.5-lightning:free",
    "inclusionai/ling-3.0-flash-vl:free",
]

for m in models:
    t0 = time.time()
    try:
        r = requests.post(
            "https://openrouter.ai/api/v1/chat/completions",
            headers={"Authorization": f"Bearer {key}"},
            json={"model": m, "messages": [{"role": "user", "content": "Say hello in 3 words"}]},
            timeout=(4, 6)
        )
        dt = time.time() - t0
        if r.status_code == 200:
            content = r.json()["choices"][0]["message"]["content"]
            print(f"SUCCESS {m}: {dt:.2f}s | {content.strip()[:40]}")
        else:
            print(f"HTTP {r.status_code} {m}: {dt:.2f}s | {r.text[:80]}")
    except Exception as e:
        print(f"FAILED {m}: {type(e).__name__} ({time.time()-t0:.2f}s)")
