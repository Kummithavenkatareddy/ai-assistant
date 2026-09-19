import os
import sys
import time
import psutil
from PIL import Image, ImageDraw, ImageFont

def create_test_image(path: str = "scratch/test_vision_input.png"):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    img = Image.new("RGB", (320, 240), color=(30, 144, 255))  # Dodger blue background
    draw = ImageDraw.Draw(img)
    # Draw a prominent yellow circle and a red rectangle
    draw.ellipse([60, 40, 160, 140], fill=(255, 215, 0), outline=(255, 255, 255), width=3)
    draw.rectangle([180, 100, 280, 200], fill=(220, 20, 60), outline=(255, 255, 255), width=3)
    img.save(path)
    print(f"Created test image at: {path}")
    return path

def main():
    print("=" * 60)
    print("STANDALONE OPENVINO QWEN2.5-VL-7B-INT4 VERIFICATION")
    print("=" * 60)

    model_dir = os.path.abspath("models/Qwen2.5-VL-7B-int4")
    print(f"Target model directory: {model_dir}")

    # Check that required files exist
    req_files = [
        "openvino_language_model.xml",
        "openvino_language_model.bin",
        "openvino_vision_embeddings_model.xml",
        "openvino_vision_embeddings_model.bin",
        "openvino_vision_embeddings_merger_model.xml",
        "openvino_vision_embeddings_merger_model.bin",
        "openvino_text_embeddings_model.xml",
        "openvino_text_embeddings_model.bin",
        "openvino_tokenizer.xml",
        "openvino_tokenizer.bin",
        "openvino_detokenizer.xml",
        "openvino_detokenizer.bin",
        "config.json",
        "openvino_config.json",
        "tokenizer.json"
    ]
    missing = [f for f in req_files if not os.path.exists(os.path.join(model_dir, f))]
    if missing:
        print(f"ERROR: Missing files in model directory: {missing}")
        sys.exit(1)

    bin_size = os.path.getsize(os.path.join(model_dir, "openvino_language_model.bin"))
    print(f"openvino_language_model.bin size: {bin_size:,} bytes")
    if bin_size != 4894892665:
        print(f"ERROR: openvino_language_model.bin size mismatch! Expected 4,894,892,665, got {bin_size}")
        sys.exit(1)

    import openvino as ov
    import openvino_genai as ov_genai
    import numpy as np

    core = ov.Core()
    devices = core.available_devices
    print(f"Available OpenVINO devices: {devices}")
    gpu_name = core.get_property("GPU", "FULL_DEVICE_NAME") if "GPU" in devices else "None"
    print(f"GPU device: {gpu_name}")

    proc = psutil.Process()
    ram_before = proc.memory_info().rss / (1024 * 1024)

    # Set cache dir to speed up any repeated launches
    cache_dir = os.path.abspath("cache/openvino")
    os.makedirs(cache_dir, exist_ok=True)
    core.set_property({"CACHE_DIR": cache_dir})

    # Step 1: Initialization on GPU
    print("\n[Step 1] Initializing openvino_genai.VLMPipeline on 'GPU'...")
    t0_init = time.time()
    pipeline = ov_genai.VLMPipeline(model_dir, "GPU")
    t_init = time.time() - t0_init

    ram_after_init = proc.memory_info().rss / (1024 * 1024)
    gpu_mem = core.get_property("GPU", "GPU_MEMORY_STATISTICS")
    print(f"Pipeline initialized in: {t_init:.2f} seconds")
    print(f"Host RAM delta: +{ram_after_init - ram_before:.1f} MB (Total Host RSS: {ram_after_init:.1f} MB)")
    print(f"GPU Memory Statistics: {gpu_mem}")

    # Step 2: Text-only generation
    print("\n[Step 2] Testing Text-Only Generation...")
    text_prompt = "Reply with exactly: LOCAL MODEL OK"
    print(f"Prompt: '{text_prompt}'")
    t0_text = time.time()
    text_result = pipeline.generate(text_prompt, max_new_tokens=64)
    t_text = time.time() - t0_text
    text_output = str(text_result).strip()
    print(f"Text Latency: {t_text:.3f} seconds")
    print(f"Text Output:\n---\n{text_output}\n---")

    # Step 3: Vision generation
    print("\n[Step 3] Testing Vision Generation...")
    test_img_path = create_test_image()
    pil_img = Image.open(test_img_path).convert("RGB")
    ov_tensor = ov.Tensor(np.array(pil_img))

    vision_prompt = "Describe this image in one short sentence."
    print(f"Vision Prompt: '{vision_prompt}'")
    t0_vis = time.time()
    try:
        vis_result = pipeline.generate(vision_prompt, image=ov_tensor, max_new_tokens=128)
    except Exception:
        # Fallback to images=[ov_tensor] if image kwarg differs
        vis_result = pipeline.generate(vision_prompt, images=[ov_tensor], max_new_tokens=128)
    t_vis = time.time() - t0_vis
    vis_output = str(vis_result).strip()
    print(f"Vision Latency: {t_vis:.3f} seconds")
    print(f"Vision Output:\n---\n{vis_output}\n---")

    ram_final = proc.memory_info().rss / (1024 * 1024)
    gpu_mem_final = core.get_property("GPU", "GPU_MEMORY_STATISTICS")
    print("\n" + "=" * 60)
    print("STANDALONE TEST RESULTS SUMMARY")
    print("=" * 60)
    print(f"Status: SUCCESS")
    print(f"Device Used: GPU ({gpu_name})")
    print(f"Model Init Time: {t_init:.2f}s")
    print(f"Text Latency: {t_text:.3f}s | Output: {repr(text_output)}")
    print(f"Vision Latency: {t_vis:.3f}s | Output: {repr(vis_output)}")
    print(f"Host RAM: {ram_final:.1f} MB")
    print(f"GPU Memory Stats: {gpu_mem_final}")
    print("=" * 60)

if __name__ == "__main__":
    main()
