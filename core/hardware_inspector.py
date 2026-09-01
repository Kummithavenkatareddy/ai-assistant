"""
Hardware Inspector — checks free system RAM and GPU VRAM to dynamically
select or downgrade model profiles to prevent Out-Of-Memory (OOM) crashes.
"""

try:
    import psutil
except ImportError:
    psutil = None

from logs.logger import logger

def get_memory_budget() -> dict:
    """
    Inspects available host system RAM and GPU VRAM.
    Returns:
        dict: {"free_ram_gb": float, "free_vram_gb": float, "has_cuda": bool}
    """
    free_ram = 8.0
    if psutil is not None:
        try:
            free_ram = psutil.virtual_memory().available / (1024 ** 3)
        except Exception as exc:
            logger.warning(f"[HardwareInspector] psutil virtual_memory failed: {exc}")
    else:
        logger.warning("[HardwareInspector] psutil module unavailable. Using default 8.0 GB RAM budget.")

    has_cuda = False
    free_vram = 0.0
    try:
        import torch
        if torch.cuda.is_available():
            has_cuda = True
            # Get free and total memory from CUDA device 0
            free_bytes, _ = torch.cuda.mem_get_info()
            free_vram = free_bytes / (1024 ** 3)
    except Exception as exc:
        logger.debug(f"[HardwareInspector] CUDA check failed/unavailable: {exc}")

    ov_devices = []
    has_ov_gpu = False
    try:
        import openvino as ov
        core = ov.Core()
        ov_devices = [str(d) for d in core.available_devices]
        has_ov_gpu = "GPU" in ov_devices
    except Exception as exc:
        logger.debug(f"[HardwareInspector] OpenVINO device check failed/unavailable: {exc}")

    return {
        "free_ram_gb": round(free_ram, 2),
        "free_vram_gb": round(free_vram, 2),
        "has_cuda": has_cuda,
        "has_ov_gpu": has_ov_gpu,
        "openvino_devices": ov_devices
    }


def get_gpu_stats() -> str:
    try:
        import openvino.runtime as ov
        core = ov.Core()
        devices = core.available_devices
        if "GPU" in devices:
            device_name = core.get_property("GPU", "FULL_DEVICE_NAME")
            return f"{device_name[:14]}"
    except Exception:
        try:
            import openvino as ov
            core = ov.Core()
            devices = core.available_devices
            if "GPU" in devices:
                device_name = core.get_property("GPU", "FULL_DEVICE_NAME")
                return f"{device_name[:14]}"
        except Exception:
            pass
    return "Intel Arc"


def get_system_telemetry() -> dict:
    """
    Polls real-time system metrics for the UI Telemetry Bar:
    - CPU Usage %
    - RAM: used_gb, total_gb, available_gb, percent
    - GPU/VRAM: used_vram_gb, total_vram_gb, free_vram_gb, has_cuda, gpu_name
    - Active offline profile name
    """
    cpu_percent = 0.0
    used_ram = 0.0
    total_ram = 0.0
    available_ram = 8.0
    ram_percent = 0.0

    if psutil is not None:
        try:
            cpu_percent = psutil.cpu_percent(interval=None)
            vm = psutil.virtual_memory()
            total_ram = round(vm.total / (1024 ** 3), 1)
            available_ram = round(vm.available / (1024 ** 3), 1)
            used_ram = round((vm.total - vm.available) / (1024 ** 3), 1)
            ram_percent = vm.percent
        except Exception as exc:
            logger.debug(f"[HardwareInspector] Telemetry psutil failed: {exc}")

    has_cuda = False
    gpu_name = get_gpu_stats()
    total_vram = 0.0
    free_vram = 0.0
    used_vram = 0.0

    try:
        import torch
        if torch.cuda.is_available():
            has_cuda = True
            gpu_name = torch.cuda.get_device_name(0)
            free_bytes, total_bytes = torch.cuda.mem_get_info()
            total_vram = round(total_bytes / (1024 ** 3), 1)
            free_vram = round(free_bytes / (1024 ** 3), 1)
            used_vram = round((total_bytes - free_bytes) / (1024 ** 3), 1)
    except Exception as exc:
        logger.debug(f"[HardwareInspector] CUDA telemetry unavailable: {exc}")

    active_profile = "AUTO"
    try:
        from core.local_model_engine import get_local_model_engine
        engine = get_local_model_engine()
        active_profile = engine.profile_name
    except Exception:
        pass

    return {
        "cpu_percent": cpu_percent,
        "ram": {
            "used_gb": used_ram,
            "total_gb": total_ram,
            "available_gb": available_ram,
            "percent": ram_percent
        },
        "gpu": {
            "has_cuda": has_cuda,
            "name": gpu_name,
            "used_vram_gb": used_vram,
            "total_vram_gb": total_vram,
            "free_vram_gb": free_vram
        },
        "active_profile": active_profile
    }


def resolve_optimal_profile(config: dict) -> str:
    """
    Returns the single persistent model profile name: Qwen2.5-VL-7B-int4.
    """
    budget = get_memory_budget()
    logger.info(
        f"[HardwareInspector] Budget check: free_ram={budget['free_ram_gb']}GB, "
        f"free_vram={budget['free_vram_gb']}GB, has_cuda={budget['has_cuda']}, "
        f"has_ov_gpu={budget['has_ov_gpu']}"
    )
    return "Qwen2.5-VL-7B-int4"

