"""
OpenVINO & Intel NPU Diagnostic Script for Sam.
Phase 1: Environment & Hardware Investigation.
"""

import sys
import os
import json
import platform

print("=" * 80)
print("OPENVINO & INTEL NPU DIAGNOSTIC REPORT")
print("=" * 80)
print(f"Python: {sys.version}")
print(f"Platform: {platform.platform()} ({platform.machine()})")
print(f"Working Directory: {os.getcwd()}")
print("-" * 80)

# 1. OpenVINO Check
openvino_installed = False
ov_version = "NOT INSTALLED"
core = None
available_devices = []

try:
    import openvino as ov
    openvino_installed = True
    ov_version = getattr(ov, "__version__", "unknown")
    print(f"[OK] OpenVINO installed: version {ov_version}")
    
    core = ov.Core()
    available_devices = list(core.available_devices)
    print(f"[INFO] Available OpenVINO devices: {available_devices}")
    
    for dev in available_devices:
        try:
            full_name = core.get_property(dev, "FULL_DEVICE_NAME")
        except Exception:
            full_name = "Unknown"
        try:
            dev_type = core.get_property(dev, "DEVICE_TYPE") if "DEVICE_TYPE" in core.get_property_list(dev) else "N/A"
        except Exception:
            dev_type = "N/A"
        try:
            opt_caps = core.get_property(dev, "OPTIMIZATION_CAPABILITIES")
        except Exception:
            opt_caps = "N/A"
            
        print(f"  Device '{dev}':")
        print(f"    - Full Name: {full_name}")
        print(f"    - Capabilities: {opt_caps}")
except ImportError as exc:
    print(f"[FAIL] OpenVINO is NOT installed: {exc}")
except Exception as exc:
    print(f"[ERROR] OpenVINO initialization error: {exc}")

print("-" * 80)

# 2. OpenVINO GenAI Check
genai_installed = False
genai_version = "NOT INSTALLED"
try:
    import openvino_genai as ov_genai
    genai_installed = True
    genai_version = getattr(ov_genai, "__version__", "unknown")
    print(f"[OK] OpenVINO GenAI installed: version {genai_version}")
    
    # Check if WhisperPipeline exists in openvino_genai
    has_whisper_pipeline = hasattr(ov_genai, "WhisperPipeline") or hasattr(ov_genai, "whisper_pipeline")
    print(f"  - WhisperPipeline available in openvino_genai: {has_whisper_pipeline}")
    if hasattr(ov_genai, "WhisperPipeline"):
        print(f"  - WhisperPipeline class: {ov_genai.WhisperPipeline}")
except ImportError as exc:
    print(f"[INFO] OpenVINO GenAI is NOT installed: {exc}")
except Exception as exc:
    print(f"[ERROR] OpenVINO GenAI inspection error: {exc}")

print("-" * 80)

# 3. Check Optimum Intel / Transformers
try:
    import transformers
    print(f"[OK] Transformers installed: version {transformers.__version__}")
except ImportError:
    print("[INFO] Transformers is NOT installed")

try:
    import optimum.intel.openvino as opt_ov
    print(f"[OK] Optimum Intel installed: {opt_ov}")
except ImportError:
    print("[INFO] Optimum Intel is NOT installed")

try:
    import faster_whisper
    print(f"[OK] Faster-Whisper installed: version {getattr(faster_whisper, '__version__', 'unknown')}")
except ImportError:
    print("[INFO] Faster-Whisper is NOT installed")

print("-" * 80)

# 4. Check Local Model Files / HuggingFace Cache
hf_cache = os.path.expanduser("~/.cache/huggingface/hub")
print(f"HuggingFace Cache dir: {hf_cache}")
if os.path.exists(hf_cache):
    models_found = [d for d in os.listdir(hf_cache) if os.path.isdir(os.path.join(hf_cache, d))]
    print(f"  Models in cache ({len(models_found)}):")
    for m in models_found:
        print(f"    - {m}")
else:
    print("  HuggingFace cache does not exist.")

project_models = os.path.abspath("models")
print(f"Project models dir: {project_models}")
if os.path.exists(project_models):
    for root, dirs, files in os.walk(project_models):
        rel = os.path.relpath(root, project_models)
        if rel == ".":
            continue
        print(f"  - models/{rel} ({len(files)} files)")

print("-" * 80)

# 5. NPU Specific Diagnostics
has_npu = "NPU" in available_devices
print(f"Intel NPU Device Detected: {has_npu}")
if has_npu and core:
    try:
        npu_properties = core.get_property_list("NPU")
        print(f"  NPU property list ({len(npu_properties)} keys):")
        for prop in npu_properties[:15]:
            try:
                val = core.get_property("NPU", prop)
                print(f"    - {prop}: {val}")
            except Exception:
                pass
    except Exception as exc:
        print(f"  Error reading NPU properties: {exc}")

print("=" * 80)
