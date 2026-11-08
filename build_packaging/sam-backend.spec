# -*- mode: python ; coding: utf-8 -*-
"""
PyInstaller Specification for SAM Backend Sidecar (Windows x64).
Compiles main.py and all server, core, execution, security, and services modules
into a standalone, high-performance sidecar executable for Tauri 2 desktop supervision.
"""

import os
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

block_cipher = None
spec_dir = SPECPATH if "SPECPATH" in globals() else os.path.dirname(os.path.abspath(__file__)) if "__file__" in globals() else os.getcwd()
project_root = os.path.abspath(os.path.join(spec_dir, ".."))

# Collect submodules for dynamic frameworks (uvicorn, fastapi, pydantic, anyio)
hidden_imports = [
    "uvicorn",
    "uvicorn.logging",
    "uvicorn.loops",
    "uvicorn.loops.auto",
    "uvicorn.protocols",
    "uvicorn.protocols.http",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan",
    "uvicorn.lifespan.on",
    "fastapi",
    "starlette",
    "starlette.middleware",
    "starlette.middleware.cors",
    "websockets",
    "anyio",
    "anyio._backends",
    "anyio._backends._asyncio",
    "sqlite3",
    "cryptography",
    "psutil",
    "pydantic",
    "pydantic_core",
    "pydantic_settings",
    "server",
    "server.lifecycle",
    "server.router",
    "server.ws",
    "server.auth",
    "server.schemas",
    "core",
    "core.task_state_store",
    "core.event_bus",
    "core.request_context",
    "core.session.contracts",
    "security",
    "security.approval_manager",
    "security.capability",
    "security.audit_ledger",
    "security.filesystem_policy",
    "execution",
    "execution.tools.builtins",
    "execution.tools.calling_layer",
    "execution.adapters.files",
    "execution.adapters.safe_writer",
    "execution.security.path_sanitizer",
    "services",
    "services.assistant_manager",
    "services.config_manager",
]

# Attempt to include optional voice/audio runtime modules if installed
for optional_mod in ["pyaudiowpatch", "pyaudio", "onnxruntime", "soundfile", "kokoro_onnx"]:
    try:
        __import__(optional_mod)
        hidden_imports.append(optional_mod)
    except ImportError:
        pass

# Collect data files (e.g. config templates)
datas = [
    (os.path.join(project_root, "config"), "config"),
]

a = Analysis(
    [os.path.join(project_root, "main.py")],
    pathex=[project_root],
    binaries=[],
    datas=datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "notebook"],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="sam-backend",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,  # Set console=True for logging output captured by parent process
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="sam-backend",
)
