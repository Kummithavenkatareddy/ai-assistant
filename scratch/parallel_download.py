import os
import sys
import time
import json
import hashlib
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed

URL = "https://huggingface.co/llmware/qwen2.5-vl-7b-ov/resolve/main/openvino_language_model.bin"
EXPECTED_SIZE = 4894892665
EXPECTED_SHA256 = "27a42a920807de68e1c795720c4128f9f899f60d3a5776541dbba60532d913cc"
TARGET_DIR = os.path.abspath("models/Qwen2.5-VL-7B-int4")
FINAL_FILE = os.path.join(TARGET_DIR, "openvino_language_model.bin")
PART_FILE = os.path.join(TARGET_DIR, "openvino_language_model.bin.part")
STATE_FILE = os.path.join(TARGET_DIR, "openvino_language_model.bin.parts.json")

PART_SIZE = 32 * 1024 * 1024  # 32 MB per chunk
NUM_WORKERS = 6


def download_chunk(part_idx, start_byte, end_byte, part_file_path):
    max_retries = 6
    backoff = 2
    for attempt in range(max_retries):
        try:
            headers = {"Range": f"bytes={start_byte}-{end_byte}"}
            with requests.get(URL, headers=headers, stream=True, timeout=25) as r:
                r.raise_for_status()
                data = bytearray()
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        data.extend(chunk)
                
                expected_len = end_byte - start_byte + 1
                if len(data) != expected_len:
                    raise IOError(f"Part {part_idx}: Expected {expected_len} bytes, got {len(data)}")
                
                with open(part_file_path, "r+b") as fp:
                    fp.seek(start_byte)
                    fp.write(data)
                    fp.flush()
                return part_idx, len(data)
        except Exception as exc:
            if attempt == max_retries - 1:
                raise RuntimeError(f"Part {part_idx} failed after {max_retries} attempts: {exc}")
            time.sleep(backoff)
            backoff *= 1.5


def main():
    print(f"=== Multi-threaded Resumable Downloader ===")
    print(f"Target: {FINAL_FILE}")
    print(f"Size: {EXPECTED_SIZE:,} bytes ({EXPECTED_SIZE / (1024*1024):.2f} MB)")
    print(f"Expected SHA256: {EXPECTED_SHA256}")

    os.makedirs(TARGET_DIR, exist_ok=True)

    # 1. Initialize or check pre-allocated part file
    if not os.path.exists(PART_FILE) or os.path.getsize(PART_FILE) != EXPECTED_SIZE:
        print(f"Creating / sizing placeholder: {PART_FILE}...")
        with open(PART_FILE, "wb") as f:
            f.seek(EXPECTED_SIZE - 1)
            f.write(b"\x00")
            f.flush()

    # 2. Load completed parts state
    completed_parts = set()
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                completed_parts = set(json.load(f))
        except Exception:
            completed_parts = set()

    # 3. Calculate all parts
    parts = []
    start = 0
    part_idx = 0
    while start < EXPECTED_SIZE:
        end = min(start + PART_SIZE - 1, EXPECTED_SIZE - 1)
        parts.append((part_idx, start, end))
        start = end + 1
        part_idx += 1

    total_parts = len(parts)
    remaining_parts = [p for p in parts if p[0] not in completed_parts]
    downloaded_bytes = sum((p[2] - p[1] + 1) for p in parts if p[0] in completed_parts)

    print(f"Total parts: {total_parts} | Already completed: {len(completed_parts)} | Remaining: {len(remaining_parts)}")
    print(f"Initial progress: {downloaded_bytes / (1024*1024):.2f} MB / {EXPECTED_SIZE / (1024*1024):.2f} MB ({downloaded_bytes / EXPECTED_SIZE * 100:.1f}%)")

    t_start = time.time()
    session_downloaded = 0
    save_interval = 5
    counter = 0

    if remaining_parts:
        with ThreadPoolExecutor(max_workers=NUM_WORKERS) as executor:
            future_to_part = {
                executor.submit(download_chunk, p[0], p[1], p[2], PART_FILE): p
                for p in remaining_parts
            }

            for future in as_completed(future_to_part):
                p_idx, b_len = future.result()
                completed_parts.add(p_idx)
                session_downloaded += b_len
                downloaded_bytes += b_len
                counter += 1

                elapsed = time.time() - t_start
                rate_mb_s = (session_downloaded / (1024 * 1024)) / max(elapsed, 0.1)
                rem_bytes = EXPECTED_SIZE - downloaded_bytes
                eta_s = rem_bytes / (rate_mb_s * 1024 * 1024) if rate_mb_s > 0 else 0
                pct = downloaded_bytes / EXPECTED_SIZE * 100

                print(
                    f"[{pct:5.1f}%] Part {p_idx+1:3d}/{total_parts} done | "
                    f"{downloaded_bytes / (1024*1024):.1f}/{EXPECTED_SIZE / (1024*1024):.1f} MB | "
                    f"{rate_mb_s:.2f} MB/s | ETA: {eta_s:.0f}s",
                    flush=True
                )

                if counter % save_interval == 0 or len(completed_parts) == total_parts:
                    with open(STATE_FILE + ".tmp", "w") as f:
                        json.dump(list(completed_parts), f)
                    os.replace(STATE_FILE + ".tmp", STATE_FILE)

    print("\nAll chunks downloaded successfully. Starting SHA256 integrity verification...")
    t_hash = time.time()
    hasher = hashlib.sha256()
    with open(PART_FILE, "rb") as f:
        while chunk := f.read(16 * 1024 * 1024):
            hasher.update(chunk)
    actual_hash = hasher.hexdigest()
    hash_time = time.time() - t_hash
    print(f"Calculated SHA256 in {hash_time:.2f}s: {actual_hash}")

    if actual_hash.lower() != EXPECTED_SHA256.lower():
        print(f"FATAL ERROR: SHA256 MISMATCH!\nExpected: {EXPECTED_SHA256}\nActual:   {actual_hash}", file=sys.stderr)
        sys.exit(1)

    print("Integrity verification SUCCESS! Renaming to final destination...")
    if os.path.exists(FINAL_FILE):
        os.remove(FINAL_FILE)
    os.rename(PART_FILE, FINAL_FILE)

    if os.path.exists(STATE_FILE):
        os.remove(STATE_FILE)

    final_size = os.path.getsize(FINAL_FILE)
    print(f"Final file in place: {FINAL_FILE} ({final_size:,} bytes)")
    print("DOWNLOAD AND INTEGRITY VALIDATION FULLY COMPLETE!")


if __name__ == "__main__":
    main()
