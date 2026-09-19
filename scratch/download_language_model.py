import sys
import time
import os
from huggingface_hub import hf_hub_download

print("[DOWNLOAD] Starting official Hugging Face download for 'openvino_language_model.bin'...")
print("[DOWNLOAD] Target repo: llmware/qwen2.5-vl-7b-ov")
print("[DOWNLOAD] Target local_dir: models/Qwen2.5-VL-7B-int4")

t0 = time.time()
try:
    path = hf_hub_download(
        repo_id="llmware/qwen2.5-vl-7b-ov",
        filename="openvino_language_model.bin",
        local_dir="models/Qwen2.5-VL-7B-int4",
    )
    duration = time.time() - t0
    size = os.path.getsize(path)
    print(f"[DOWNLOAD] SUCCESS: Downloaded in {duration:.2f}s!")
    print(f"[DOWNLOAD] File path: {path}")
    print(f"[DOWNLOAD] File size: {size:,} bytes ({size / (1024 * 1024):.2f} MB)")
except Exception as e:
    print(f"[DOWNLOAD] ERROR: {e}", file=sys.stderr)
    sys.exit(1)
