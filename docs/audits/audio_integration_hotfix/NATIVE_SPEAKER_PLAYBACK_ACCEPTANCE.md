# Audio Integration Hotfix — 03. Native Speaker Playback Acceptance

## 1. Two Real Bugs Found in `services/audio/audio_output.py`

1. **Hardcoded Realtek Speaker + WASAPI-only rejection:**
   - `_resolve_realtek_device()` hardcoded `"realtek" in name.lower() and "speaker" in name.lower() and "wasapi" in api.lower()`.
   - Live Windows default output query (`pa.get_default_output_device_info()`) revealed the owner's active output is **`Headphones (OnePlus Buds 4)`** (`[4] MME` / `[11] DirectSound` / `[16] WASAPI`) — **SAM was ignoring the active Bluetooth headphones!**
   - `_execute_playback()` also hard-failed if `"wasapi" not in host_api.lower()`.
2. **Mono-to-Stereo `(N, 1)` bug & `int16` RMS overflow:**
   - `_resample_to_production_rate()` hardcoded `target_rate = 48000` (ignoring `44100 Hz` devices) and returned shape `(N, 1)` for mono input.
   - `if int16_pcm.ndim == 1:` skipped duplicating `(N, 1)` mono to stereo (`channels=2`), opening a **1-channel** stream on a **2-channel** Bluetooth endpoint!
   - `np.square(int16)` overflowed producing `RuntimeWarning: invalid value encountered in sqrt`.

## 2. Fixes Applied

- Output resolution order: explicit `SAM_OUTPUT_DEVICE` → **active Windows default output device** (e.g., `Headphones (OnePlus Buds 4)` when active!) → Realtek Speaker fallback (`DirectSound > WASAPI > MME`).
- Resamples cleanly to the resolved device's actual `sample_rate` (`44100 Hz` or `48000 Hz`).
- Handles both `(N,)` and `(N, 1)` mono arrays by duplicating cleanly to **2-channel stereo (`channels=2`)**.
- Casts to `np.float64` before RMS computation (zero overflow warnings).
- Records authoritative `_last_playback_result` (`status`, `device_name`, `host_api`, `sample_rate`, `channels`, `frames`, `expected_sec`, `elapsed_sec`).

## 3. Live Hardware Playback Proof (`STEREO-CHK`)

```text
OUT_RESOLVED = AudioDeviceStatus(
  device_index=11,
  name='Headphones (OnePlus Buds 4)',
  host_api='Windows DirectSound',
  sample_rate=44100,
  channels=2
)
STEREO_OUT_OK = True
RESULT = {
  'request_id': 'STEREO-CHK',
  'status': 'COMPLETED',
  'device_name': 'Headphones (OnePlus Buds 4)',
  'host_api': 'Windows DirectSound',
  'sample_rate': 44100,
  'channels': 2,
  'frames': 15435,
  'expected_sec': 0.35,
  'elapsed_sec': 0.691
}
```

> Physical audibility inside your `OnePlus Buds 4` headphones remains **PENDING physical owner confirmation** (click tray → **Microphone Settings** → **Test Speaker (Tone)** / **Test SAM Voice**).
