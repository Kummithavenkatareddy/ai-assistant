#!/usr/bin/env python3
"""
Build and Deployment Script for SAM Python Backend Sidecar.
Compiles main.py into a standalone distribution and places it into src-tauri/binaries/
for Tauri 2 Windows packaging.
"""

import os
import sys
import shutil
import subprocess
import time
import urllib.request
import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TAURI_BIN_DIR = PROJECT_ROOT / "src-tauri" / "binaries"
DIST_DIR = PROJECT_ROOT / "dist" / "sam-backend"
SPEC_FILE = PROJECT_ROOT / "build_packaging" / "sam-backend.spec"


def build_sidecar(clean: bool = False) -> bool:
    print("=" * 60)
    print("Building SAM Python Backend Sidecar with PyInstaller...")
    print("=" * 60)

    TAURI_BIN_DIR.mkdir(parents=True, exist_ok=True)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--distpath",
        str(PROJECT_ROOT / "dist"),
        "--workpath",
        str(PROJECT_ROOT / "build"),
    ]
    if clean:
        cmd.append("--clean")
    cmd.append(str(SPEC_FILE))

    print(f"Executing: {' '.join(cmd)}")
    start_time = time.time()
    res = subprocess.run(cmd, cwd=str(PROJECT_ROOT))
    elapsed = time.time() - start_time

    if res.returncode != 0:
        print(f"[ERROR] PyInstaller compilation failed with code {res.returncode}")
        return False

    print(f"[SUCCESS] PyInstaller compilation succeeded in {elapsed:.2f}s")

    # Target directory in src-tauri/binaries/sam-backend
    dest_dir = TAURI_BIN_DIR / "sam-backend"
    if dest_dir.exists():
        shutil.rmtree(dest_dir)

    print(f"Copying sidecar bundle to: {dest_dir}")
    shutil.copytree(DIST_DIR, dest_dir)

    dest_exe = dest_dir / "sam-backend.exe"
    if dest_exe.exists():
        print(f"Primary executable ready at: {dest_exe}")

    return True


def verify_sidecar(port: int = 9876) -> bool:
    print("-" * 60)
    print(f"Verifying Sidecar Executable on Port {port}...")
    print("-" * 60)

    exe_path = TAURI_BIN_DIR / "sam-backend" / "sam-backend.exe"
    if not exe_path.exists():
        exe_path = TAURI_BIN_DIR / "sam-backend-x86_64-pc-windows-msvc.exe"

    if not exe_path.exists():
        print(f"[ERROR] Executable not found at {exe_path}")
        return False

    test_token = "sam_test_verification_token_123"
    env = os.environ.copy()
    env["SAM_AUTH_TOKEN"] = test_token

    proc = subprocess.Popen(
        [str(exe_path), "--server", "--port", str(port), "--headless"],
        cwd=str(exe_path.parent),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    health_url = f"http://127.0.0.1:{port}/health"
    healthy = False
    start = time.time()

    print(f"Waiting for sidecar response at {health_url}...")
    while time.time() - start < 15:
        try:
            req = urllib.request.Request(health_url)
            with urllib.request.urlopen(req, timeout=1.0) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode())
                    print(f"[HEALTH OK] Sidecar response: {data}")
                    healthy = True
                    break
        except Exception:
            time.sleep(0.5)

    # Terminate process
    print("Stopping test sidecar process...")
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()

    if healthy:
        print("[VERIFICATION PASSED] Sidecar started, responded to /health, and terminated cleanly.")
    else:
        stdout, stderr = proc.communicate()
        print(f"[VERIFICATION FAILED] Stdout:\n{stdout.decode('utf-8', errors='ignore')}")
        print(f"Stderr:\n{stderr.decode('utf-8', errors='ignore')}")

    return healthy


if __name__ == "__main__":
    success = build_sidecar()
    if success and "--verify" in sys.argv:
        verified = verify_sidecar()
        sys.exit(0 if verified else 1)
    sys.exit(0 if success else 1)
