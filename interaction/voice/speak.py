import time
import threading
import traceback
from typing import Optional
from logs.logger import logger
from services.tts_service import get_tts_service

_last_spoken_text = ""
_last_spoken_time = 0.0
_speak_lock = threading.Lock()


def mark_user_event_emitted(text: str) -> None:
    """Marks response text as already emitted on user event stream so speak() does not duplicate it."""
    global _last_spoken_text, _last_spoken_time
    clean = text.strip() if text else ""
    if not clean:
        return
    with _speak_lock:
        _last_spoken_text = clean
        _last_spoken_time = time.time()


def _ensure_user_event(text: str) -> None:
    global _last_spoken_text, _last_spoken_time
    clean = text.strip() if text else ""
    if not clean:
        return
    now = time.time()
    with _speak_lock:
        if clean == _last_spoken_text and (now - _last_spoken_time) < 10.0:
            return
        _last_spoken_text = clean
        _last_spoken_time = now
    try:
        from events.user_stream import emit_user_event
        emit_user_event("SAM_RESPONSE", clean)
    except Exception:
        pass


def speak(
    text: str,
    completed_event: Optional[threading.Event] = None,
    request_id: Optional[str] = None,
    session_id: Optional[str] = None,
    emit_user_event: bool = True,
    turn_id: Optional[str] = None,
    response_generation: Optional[int] = None,
) -> None:
    """Speaks the given text asynchronously using the TTSService worker thread."""
    if not text or not text.strip():
        logger.warning("[TTS] Discarding empty speech enqueue request.")
        if completed_event:
            completed_event.set()
        return

    if emit_user_event:
        _ensure_user_event(text)
    logger.info(f"Sam says (enqueued): '{text}'")

    from config.settings import get_voice_provider
    provider = get_voice_provider()

    if provider == "GEMINI":
        # GEMINI: Output audio is streamed natively by the persistent Gemini Live session.
        # Kokoro is never invoked.
        try:
            from interaction.voice.pipeline_factory import get_active_voice_pipeline
            active = get_active_voice_pipeline()
            if active and hasattr(active, "speak"):
                active.speak(text, completed_event=completed_event)
                return
        except Exception as exc:
            logger.warning(f"[TTS] Error dispatching to active Gemini voice pipeline: {exc}")
        if completed_event:
            completed_event.set()
        return

    if provider == "SARVAM":
        # SARVAM: Output audio is synthesized by Sarvam streaming TTS.
        # Kokoro is never invoked.
        try:
            from interaction.voice.pipeline_factory import get_active_voice_pipeline
            active = get_active_voice_pipeline()
            if active and hasattr(active, "speak"):
                active.speak(text, completed_event=completed_event)
                return
        except Exception as exc:
            logger.warning(f"[TTS] Error dispatching to active Sarvam voice pipeline: {exc}")
        if completed_event:
            completed_event.set()
        return

    # LOCAL: Default production Kokoro TTS pipeline
    import os
    if os.getenv("ENABLE_FRONTEND", "true").lower().strip() == "false":
        print(f"\033[96m[SAM]\033[0m\n{text}\n")
    if session_id or turn_id or response_generation is not None:
        get_tts_service().speak(
            text,
            request_id=request_id,
            completed_event=completed_event,
            session_id=session_id,
            turn_id=turn_id,
            response_generation=response_generation,
        )
    else:
        get_tts_service().speak(text, request_id=request_id, completed_event=completed_event)

def interrupt_speech(
    request_id: Optional[str] = None,
    session_id: Optional[str] = None,
    turn_id: Optional[str] = None,
    response_generation: Optional[int] = None,
    source: str = "direct",
) -> None:
    """Interrupt any active speech immediately and flush the queue across all providers."""
    caller_stack = traceback.extract_stack(limit=3)
    caller_info = f"{caller_stack[-2].filename}:{caller_stack[-2].lineno}:{caller_stack[-2].name}" if len(caller_stack) >= 2 else "unknown"
    logger.info(
        f"[TTS][INTERRUPT_REQUESTED] req_id={request_id} session_id={session_id} turn_id={turn_id} "
        f"gen={response_generation} source={source} caller_thread={threading.current_thread().name} caller={caller_info}"
    )
    from config.settings import get_voice_provider
    provider = get_voice_provider()
    if provider in ("GEMINI", "SARVAM"):
        try:
            from interaction.voice.pipeline_factory import get_active_voice_pipeline
            active = get_active_voice_pipeline()
            if active and hasattr(active, "interrupt"):
                active.interrupt()
        except Exception:
            pass
    get_tts_service().interrupt(
        request_id=request_id,
        source=source,
        session_id=session_id,
        turn_id=turn_id,
        response_generation=response_generation,
    )

def cancel_speech(
    request_id: Optional[str] = None,
    session_id: Optional[str] = None,
    turn_id: Optional[str] = None,
    response_generation: Optional[int] = None,
) -> None:
    """Cancel any active speech and flush the queue across all providers."""
    caller_stack = traceback.extract_stack(limit=3)
    caller_info = f"{caller_stack[-2].filename}:{caller_stack[-2].lineno}:{caller_stack[-2].name}" if len(caller_stack) >= 2 else "unknown"
    logger.info(
        f"[TTS][INTERRUPT_REQUESTED] req_id={request_id} session_id={session_id} turn_id={turn_id} "
        f"gen={response_generation} source=speak.cancel_speech caller_thread={threading.current_thread().name} caller={caller_info}"
    )
    from config.settings import get_voice_provider
    provider = get_voice_provider()
    if provider in ("GEMINI", "SARVAM"):
        try:
            from interaction.voice.pipeline_factory import get_active_voice_pipeline
            active = get_active_voice_pipeline()
            if active and hasattr(active, "interrupt"):
                active.interrupt()
        except Exception:
            pass
    get_tts_service().interrupt(
        request_id=request_id,
        source="cancel",
        session_id=session_id,
        turn_id=turn_id,
        response_generation=response_generation,
    )

def replace_speech(text: str) -> None:
    """Stop active speech, flush queue, and speak the new text immediately."""
    logger.info(f"[TTS][INTERRUPT_REQUESTED] source=speak.replace_speech caller_thread={threading.current_thread().name}")
    tts = get_tts_service()
    tts.interrupt()
    tts.speak(text)
