import sys
import os
import subprocess
import time

chrome_exe = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
user_data = r"C:\Users\kvred\AppData\Local\Google\Chrome\User Data\SAM_Profile"
os.makedirs(user_data, exist_ok=True)

args = [
    chrome_exe,
    "--remote-debugging-port=9222",
    "--remote-allow-origins=*",
    f"--user-data-dir={user_data}",
    "--no-first-run",
    "--no-default-browser-check",
]

print("[CHROME_DAEMON] Starting Chrome CDP...")
sys.stdout.flush()
proc = subprocess.Popen(args)
try:
    proc.wait()
except Exception as e:
    proc.terminate()
