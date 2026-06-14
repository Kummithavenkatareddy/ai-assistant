"""
Build script for packaging Buddy into a Windows Executable.
"""

import subprocess
import sys
import os
import shutil

def build():
    print("Starting PyInstaller build...")
    
    # We use subprocess to call the pyinstaller CLI
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--onefile",
        "--noconsole",
        "--icon=assets/icon.ico",
        "--name", "Buddy",
        "main.py"
    ]
    
    result = subprocess.run(cmd)
    
    if result.returncode != 0:
        print("Build failed.")
        sys.exit(result.returncode)
        
    print("Build successful. Output in 'dist/Buddy.exe'.")
    
    # Copy essential directories to dist/ so the executable has its configuration
    print("Copying config and database to dist/...")
    os.makedirs("dist", exist_ok=True)
    if os.path.exists("config") and not os.path.exists("dist/config"):
        shutil.copytree("config", "dist/config")
    
    # Also needs an empty database/ logs/ directory
    os.makedirs("dist/database", exist_ok=True)
    os.makedirs("dist/logs", exist_ok=True)
    
    if os.path.exists(".env"):
        shutil.copy(".env", "dist/.env")
        print("Copied .env")

if __name__ == "__main__":
    build()
