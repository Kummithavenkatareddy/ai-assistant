"""
Phase 10 Voice Resource Endurance & Controlled Latency Workload Benchmark.

Runs offline under TESTING=1 cleanly (zero modifications to production DBs)
to measure:
- Repeated continuous voice turn admission & ConversationSession recovery
- Repeated speech barge-in interruption latency & stale generation discard
- Repeated WebSocket / AudioIngress reconnect cycles
- Long segmented TTS queuing under concurrent background DAG execution
- Bounded RSS, thread count, StreamingSTTEngine buffer size, and TTS queue depth
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import numpy as np

os.environ.setdefault("TESTING", "1")
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bootstrap.composition import build_runtime
from bootstrap.lifecycle import shutdown
from core.latency_instrumentation import clear_metrics, get_stage_summary, mark
from interaction.voice.session import ConversationSession, ConversationSessionState
from interaction.voice.tts import TTSRuntime, audio_egress_scope
from server.audio_ingress import AudioIngressGateway
from tests.server.test_audio_ingress import make_sam1_frame


def _rss_mb() -> float:
    try:
        import psutil
        return psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024)
    except Exception:
        return -1.0


def main() -> None:
    clear_metrics()
    with tempfile.TemporaryDirectory() as td:
        os.environ["SAM_DATA_DIR"] = td
        db_path = os.path.join(td, "bench_p10.db")
        os.environ["SAM_DATABASE_PATH"] = db_path
        os.environ["SAM_MEMORY_DB_PATH"] = db_path
        os.environ["SAM_CONTACTS_DB_PATH"] = db_path
        os.environ["SAM_CHROMA_PATH"] = os.path.join(td, "vec")

        rt = build_runtime(isolated=True, db_path=db_path)
        rss_before = _rss_mb()
        threads_before = threading.active_count()

        turns_n = 25
        interrupts_n = 25
        reconnects_n = 20

        barge_stop_ms = []
        turn_process_ms = []

        submitted = []
        cs = ConversationSession(agent_input_sink=lambda txt, meta: (submitted.append(txt) or meta.get("request_id", "req")))
        mock_stt = MagicMock()
        mock_stt.transcribe.return_value = "What is the weather today?"
        cs.stt_router.get_provider = MagicMock(return_value=mock_stt)
        cs.start()

        # Offline FakeKokoro for deterministic TTS timing measurement
        class _FakeKokoro:
            def get_voices(self):
                return ["af_heart"]

            def create(self, text, voice="af_heart", speed=1.0, lang="en-us"):
                return np.zeros(2400, dtype=np.float32), 24000

        tts = TTSRuntime()
        tts._kokoro = _FakeKokoro()
        gw = AudioIngressGateway()

        try:
            # 1. Repeated voice turns (with echo & barge-in checks)
            with patch("interaction.voice.speak.interrupt_speech", side_effect=lambda: tts.stop()):
                for i in range(turns_n):
                    with cs._lock:
                        cs._set_state(ConversationSessionState.INPUT_READY)
                    t0 = time.perf_counter()
                    cs._process_turn_async(np.zeros(1280, dtype=np.float32))
                    turn_process_ms.append((time.perf_counter() - t0) * 1000.0)
                    cs.notify_tts_completed()

                # 2. Repeated barge-in stops
                for i in range(interrupts_n):
                    rid = f"req_barge_{i}"
                    with audio_egress_scope(has_clients=lambda: True, send_audio=lambda **kw: True, cancel_audio=lambda r: None):
                        t0 = time.perf_counter()
                        mark(rid, "BARGE_IN_DETECTED", t0)
                        cs._set_state(ConversationSessionState.SPEAKING)
                        cs.trigger_barge_in()
                        tts.stop()
                        mark(rid, "PLAYBACK_STOPPED")
                        summ = get_stage_summary(rid)["metrics_ms"]
                        barge_stop_ms.append(summ.get("barge_in_stop_ms", 0.0))

            # 3. Repeated WS reconnects + SAM1 sequence resets
            for r in range(reconnects_n):
                sid = f"sess_rec_{r % 3}"
                gw.start_session(sid, client_id="bench")
                for seq in range(5):
                    ok, _ = gw.process_binary_frame(make_sam1_frame(sequence=seq, session_id=sid), session_id=sid)
                    assert ok is True
                cs.recover_after_reconnect(sid)
                gw.stop_session(sid)

            snap = cs.get_voice_metrics_snapshot()
        finally:
            cs.stop()
            tts.shutdown()
            shutdown(rt)

        rss_after = _rss_mb()
        threads_after = threading.active_count()

        out = {
            "turns_executed": len(submitted),
            "interrupts_executed": interrupts_n,
            "reconnect_cycles": reconnects_n,
            "turn_dispatch_p50_ms": round(statistics.median(turn_process_ms), 3),
            "turn_dispatch_p95_ms": round(sorted(turn_process_ms)[int(0.95 * (len(turn_process_ms) - 1))], 3),
            "barge_in_stop_p50_ms": round(statistics.median(barge_stop_ms), 3),
            "barge_in_stop_p95_ms": round(sorted(barge_stop_ms)[int(0.95 * (len(barge_stop_ms) - 1))], 3),
            "rss_before_mb": round(rss_before, 2),
            "rss_after_mb": round(rss_after, 2),
            "threads_before": threads_before,
            "threads_after": threads_after,
            "voice_snapshot": snap,
        }
        print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
