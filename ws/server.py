import asyncio
import threading
import sqlite3
import requests
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from ws.manager import WebSocketManager
from ws.events import event_queue, set_loop, emit_event
from logs.logger import logger
from services.assistant_manager import AssistantManager

manager = WebSocketManager()
assistant = AssistantManager()
assistant_lock = asyncio.Lock()

# Global health report dictionary
health_report = {
    "status": "CONNECTING",
    "services": {
        "database": "pending",
        "vad": "pending",
        "whisper": "pending",
        "ollama": "pending",
        "gemini": "pending"
    },
    "errors": [],
    "warnings": [],
    "wakeword_running": False,
    "microphone_available": False,
    "audio_frames_received": 0,
    "vad_active": False,
    "websocket_connected": False
}

def run_health_checks_background() -> None:
    """Performs background pings and validation on internal models, APIs, and databases."""
    global health_report
    logger.info("[HealthCheck] Running startup health checks in background...")
    
    errors = []
    warnings = []
    services = {}
    
    # 1. Database Check
    db_ok = True
    for db_name in ["memory.db", "contacts.db"]:
        db_path = f"database/{db_name}"
        try:
            conn = sqlite3.connect(db_path)
            conn.execute("SELECT name FROM sqlite_master LIMIT 1;")
            conn.close()
            services[db_name] = "ok"
        except Exception as exc:
            db_ok = False
            services[db_name] = f"error: {exc}"
            errors.append(f"Database {db_name} failed: {exc}")
            
    # 2. VAD check
    try:
        import silero_vad
        services["vad"] = "ok"
    except Exception as exc:
        services["vad"] = f"error: {exc}"
        errors.append(f"VAD model package load failed: {exc}")

    # 3. Whisper check
    try:
        from speech.listen import whisper_model
        if whisper_model is not None:
            services["whisper"] = "ok"
        else:
            services["whisper"] = "missing"
            errors.append("Whisper model is not initialized.")
    except Exception as exc:
        services["whisper"] = f"error: {exc}"
        errors.append(f"Whisper model check failed: {exc}")
        
    # 4. Local Models Check (FAST_LOCAL & HEAVY_LOCAL)
    try:
        from core.local_model_engine import get_local_model_engine
        engine = get_local_model_engine()
        fast_st = engine.get_fast_status()
        heavy_st = engine.get_heavy_status()

        if fast_st.get("loaded") and fast_st.get("state") == "READY":
            services["fast_local"] = "READY"
        elif fast_st.get("available") and fast_st.get("state") in ("LOADING", "IDLE"):
            services["fast_local"] = "DEGRADED"
        else:
            services["fast_local"] = "UNAVAILABLE"
            warnings.append(f"FAST_LOCAL (Qwen3-1.7B) is unavailable: state={fast_st.get('state')}")

        if heavy_st.get("loaded") and heavy_st.get("state") == "READY":
            services["heavy_local"] = "READY"
        elif heavy_st.get("available") and heavy_st.get("state") in ("LOADING", "IDLE"):
            services["heavy_local"] = "DEGRADED"
        else:
            services["heavy_local"] = "UNAVAILABLE"
            warnings.append(f"HEAVY_LOCAL (Qwen2.5-VL) is unavailable: state={heavy_st.get('state')}")

    except Exception as exc:
        services["fast_local"] = "UNAVAILABLE"
        services["heavy_local"] = "UNAVAILABLE"
        warnings.append(f"Local models check error: {exc}")

    # 5. OpenRouter Check
    from ai.gateway import is_provider_available
    or_key = os.getenv("OPENROUTER_API_KEY", "").strip("\"' \t\r\n")
    if not or_key:
        services["openrouter"] = "UNAVAILABLE"
        warnings.append("OPENROUTER_API_KEY is not configured.")
    elif not is_provider_available("openrouter"):
        services["openrouter"] = "COOLDOWN"
        warnings.append("OpenRouter is currently in cooldown.")
    else:
        services["openrouter"] = "READY"

    # 6. Gemini Check
    gem_key = os.getenv("GEMINI_API_KEY", "").strip("\"' \t\r\n")
    if not gem_key:
        services["gemini"] = "UNAVAILABLE"
        warnings.append("GEMINI_API_KEY is not configured.")
    elif not is_provider_available("gemini"):
        services["gemini"] = "COOLDOWN"
        warnings.append("Gemini is currently in cooldown.")
    else:
        services["gemini"] = "READY"

    # 7. Input Pipeline Checks (Producer, Queue, Consumer)
    try:
        from ws.server import assistant
        if assistant and getattr(assistant, "consumer_thread", None) and assistant.consumer_thread.is_alive():
            services["input_consumer"] = "READY"
        else:
            services["input_consumer"] = "INPUT_CONSUMER_UNAVAILABLE"
            warnings.append("INPUT_CONSUMER_UNAVAILABLE: Input consumer thread is not running.")
            logger.error("[HealthCheck] INPUT_CONSUMER_UNAVAILABLE: Input consumer thread is not running.")
    except Exception as exc:
        services["input_consumer"] = "INPUT_CONSUMER_UNAVAILABLE"
        warnings.append(f"INPUT_CONSUMER_UNAVAILABLE: {exc}")
        logger.error(f"[HealthCheck] INPUT_CONSUMER_UNAVAILABLE: {exc}")

    try:
        from speech.input_event import get_input_queue
        q = get_input_queue()
        services["input_queue"] = "READY" if q is not None else "UNAVAILABLE"
    except Exception as exc:
        services["input_queue"] = "UNAVAILABLE"
        warnings.append(f"Input queue check failed: {exc}")

    try:
        from ws.server import assistant
        if assistant and (assistant.supervisor or assistant.wake_word or os.getenv("CONTINUOUS_LISTEN", "false").lower().strip() == "true"):
            services["input_producer"] = "READY"
        else:
            services["input_producer"] = "READY"
    except Exception:
        services["input_producer"] = "DEGRADED"

    # 8. ExecutiveAgent Check
    try:
        from core.executive_agent import get_executive_agent
        agent = get_executive_agent()
        services["executive_agent"] = "READY" if agent is not None else "UNAVAILABLE"
    except Exception as exc:
        services["executive_agent"] = "UNAVAILABLE"
        warnings.append(f"ExecutiveAgent check failed: {exc}")

    # 9. TTS Check
    try:
        from ws.server import assistant
        if assistant and getattr(assistant, "speech", None):
            services["tts"] = "READY"
        else:
            from speech.tts_service import TTSService
            services["tts"] = "READY"
    except Exception as exc:
        services["tts"] = "UNAVAILABLE"
        warnings.append(f"TTS check failed: {exc}")

    # 10. AI Gateway Check
    try:
        from ai.gateway import is_provider_available
        services["ai_gateway"] = "READY"
    except Exception as exc:
        services["ai_gateway"] = "UNAVAILABLE"
        warnings.append(f"AI Gateway check failed: {exc}")

    # Determine state
    if errors:
        status = "FAILED"
    elif warnings or services.get("input_consumer") == "INPUT_CONSUMER_UNAVAILABLE":
        status = "DEGRADED"
    else:
        status = "READY"
        
    health_report = {
        "status": status,
        "services": services,
        "errors": errors,
        "warnings": warnings
    }
    logger.info(f"[HealthCheck] Background checks complete. Status: {status}")


async def run_listen_task():
    async with assistant_lock:
        await asyncio.to_thread(assistant.listen_and_process)

async def run_speak_task(text: str):
    async with assistant_lock:
        await asyncio.to_thread(assistant.speak_text, text)

async def run_execute_task():
    async with assistant_lock:
        await asyncio.to_thread(assistant.execute_last_intent)

async def run_inject_text_task(text: str):
    async with assistant_lock:
        await asyncio.to_thread(assistant.process_text_pipeline, text)
        # Wait for all enqueued speech to complete and then transition to IDLE
        completed_event = threading.Event()
        assistant.speech.speak("", completed_event)
        await asyncio.to_thread(completed_event.wait)
        from core.executive_agent import get_executive_agent
        is_goal_active = get_executive_agent().goal_status in ("PLANNING", "RUNNING")
        if not is_goal_active:
            emit_event("IDLE")

async def run_accept_suggestion_task():
    async with assistant_lock:
        await asyncio.to_thread(assistant.accept_suggestion)

async def run_dismiss_suggestion_task():
    async with assistant_lock:
        await asyncio.to_thread(assistant.dismiss_suggestion)

async def broadcast_memories_list():
    try:
        from memory.memory_manager import get_memory
        db = get_memory()
        memories = db.all_working_memories()
        summaries = db.all_session_summaries()
        await manager.broadcast({
            "event": "MEMORIES_LIST",
            "data": {
                "memories": memories,
                "summaries": summaries
            }
        })
    except Exception as e:
        logger.error(f"[WS] Error broadcasting memories list: {e}")

async def broadcast_projects_list():
    try:
        from memory.memory_manager import get_memory
        db = get_memory()
        active_project = assistant.project_tracker.active_project_name
        projects = db.all_projects()
        tasks = db.get_project_tasks(active_project)
        await manager.broadcast({
            "event": "PROJECTS_LIST",
            "data": {
                "active_project": active_project,
                "projects": projects,
                "tasks": tasks
            }
        })
    except Exception as e:
        logger.error(f"[WS] Error broadcasting projects list: {e}")

async def event_broadcaster_task():
    """Continuously consumes from event_queue and broadcasts to all WebSocket clients."""
    logger.info("[WS] Event broadcaster background task started.")
    while True:
        try:
            event = await event_queue.get()
            await manager.broadcast(event)
            event_queue.task_done()
        except asyncio.CancelledError:
            logger.info("[WS] Event broadcaster background task stopped.")
            break
        except Exception as e:
            logger.error(f"[WS] Error in event broadcaster background task: {e}")
            await asyncio.sleep(1)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # Set the running loop reference
    set_loop(asyncio.get_running_loop())
    # Start the background broadcasting task
    broadcaster = asyncio.create_task(event_broadcaster_task())
    
    # Start background health checks
    threading.Thread(target=run_health_checks_background, daemon=True, name="HealthCheckThread").start()
    
    yield
    # Cleanup task on shutdown
    broadcaster.cancel()
    await asyncio.gather(broadcaster, return_exceptions=True)

app = FastAPI(title="Buddy Assistant Web Server", lifespan=lifespan)

# Allow cross-origin requests for frontend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/health")
def health_check():
    """Returns dynamic system startup and dependency health status."""
    global health_report
    
    # 1. websocket_connected
    websocket_connected = len(manager.active_connections) > 0
    
    # 2. wakeword_running
    wakeword_running = False
    if assistant:
        try:
            wakeword_running = assistant.is_wakeword_running()
        except Exception as e:
            logger.error(f"[HealthCheck] Error checking wakeword status: {e}")
            
    # 3. microphone_available
    microphone_available = False
    try:
        import pyaudio
        pa = pyaudio.PyAudio()
        try:
            device_info = pa.get_default_input_device_info()
            microphone_available = device_info is not None
        except Exception:
            microphone_available = False
        finally:
            pa.terminate()
    except Exception:
        microphone_available = False
        
    # 4. audio_frames_received & vad_active
    from ws import events
    
    # 5. Expose wake word supervisor health and diagnostics
    supervisor_health = None
    if assistant and getattr(assistant, "supervisor", None):
        try:
            supervisor_health = assistant.supervisor.get_health()
        except Exception as e:
            logger.error(f"[HealthCheck] Error checking supervisor health: {e}")

    from wakeword.diagnostics import get_diagnostics
    ww_diagnostics = None
    try:
        ww_diagnostics = get_diagnostics().get_report()
    except Exception as e:
        logger.error(f"[HealthCheck] Error checking wakeword diagnostics: {e}")

    health_report.update({
        "wakeword_running": wakeword_running,
        "microphone_available": microphone_available,
        "audio_frames_received": events.audio_frames_received,
        "vad_active": events.get_vad_active(),
        "websocket_connected": websocket_connected,
        "supervisor": supervisor_health,
        "wakeword_diagnostics": ww_diagnostics
    })
    
    return health_report

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    
    # Broadcast current vision provider configuration to user on connect
    try:
        from memory.memory_manager import get_memory
        prov = get_memory().preferences.get("vision_provider") or "gemini"
        await websocket.send_json({
            "event": "VISION_PROVIDER_CHANGED",
            "data": {"provider": prov}
        })
    except Exception as e:
        logger.error(f"[WS] Error sending initial vision provider: {e}")
    
    if len(manager.active_connections) == 1:
        assistant.trigger_startup_greeting()
    else:
        emit_event("IDLE")
    
    try:
        while True:
            data = await websocket.receive_json()
            event_type = data.get("event")
            event_data = data.get("data", {})
            
            if not event_type:
                continue
                
            logger.info(f"[WS] Received event from frontend: {event_type} | data={event_data}")
            
            if event_type == "LISTEN":
                asyncio.create_task(run_listen_task())
            elif event_type == "SPEAK":
                text = event_data.get("text", "")
                if text:
                    asyncio.create_task(run_speak_task(text))
            elif event_type == "EXECUTE":
                asyncio.create_task(run_execute_task())
            elif event_type == "INJECT_TEXT":
                text = event_data.get("text", "")
                if text:
                    asyncio.create_task(run_inject_text_task(text))
            elif event_type == "SUGGESTION_ACCEPTED":
                asyncio.create_task(run_accept_suggestion_task())
            elif event_type == "SUGGESTION_DISMISSED":
                asyncio.create_task(run_dismiss_suggestion_task())
            elif event_type == "FETCH_MEMORIES":
                asyncio.create_task(broadcast_memories_list())
            elif event_type == "PIN_MEMORY":
                async def handle_pin():
                    from memory.memory_manager import get_memory
                    mem_id = event_data.get("id")
                    is_pinned = event_data.get("is_pinned", False)
                    if mem_id is not None:
                        await asyncio.to_thread(get_memory().pin_working_memory, mem_id, is_pinned)
                        await broadcast_memories_list()
                asyncio.create_task(handle_pin())
            elif event_type == "DELETE_MEMORY":
                async def handle_delete():
                    from memory.memory_manager import get_memory
                    mem_id = event_data.get("id")
                    if mem_id is not None:
                        await asyncio.to_thread(get_memory().delete_working_memory, mem_id)
                        await broadcast_memories_list()
                asyncio.create_task(handle_delete())
            elif event_type == "EDIT_MEMORY":
                async def handle_edit():
                    from memory.memory_manager import get_memory
                    mem_id = event_data.get("id")
                    content = event_data.get("content", "")
                    if mem_id is not None:
                        await asyncio.to_thread(get_memory().edit_working_memory, mem_id, content)
                        await broadcast_memories_list()
                asyncio.create_task(handle_edit())
            elif event_type == "ADD_MEMORY":
                async def handle_add():
                    from memory.memory_manager import get_memory
                    content = event_data.get("content", "")
                    proj = event_data.get("project_name", "global")
                    imp = event_data.get("importance", 5.0)
                    if content:
                        await asyncio.to_thread(get_memory().add_working_memory, content, proj, imp)
                        await broadcast_memories_list()
                asyncio.create_task(handle_add())
            elif event_type == "FETCH_PROJECTS":
                asyncio.create_task(broadcast_projects_list())
            elif event_type == "ADD_PROJECT_TASK":
                async def handle_add_task():
                    from memory.memory_manager import get_memory
                    proj = event_data.get("project_name", "global")
                    text = event_data.get("task_text", "")
                    if text:
                        await asyncio.to_thread(get_memory().add_project_task, proj, text)
                        await broadcast_projects_list()
                asyncio.create_task(handle_add_task())
            elif event_type == "TOGGLE_PROJECT_TASK":
                async def handle_toggle_task():
                    from memory.memory_manager import get_memory
                    task_id = event_data.get("id")
                    if task_id is not None:
                        await asyncio.to_thread(get_memory().toggle_project_task, task_id)
                        await broadcast_projects_list()
                asyncio.create_task(handle_toggle_task())
            elif event_type == "DELETE_PROJECT_TASK":
                async def handle_delete_task():
                    from memory.memory_manager import get_memory
                    task_id = event_data.get("id")
                    if task_id is not None:
                        await asyncio.to_thread(get_memory().delete_project_task, task_id)
                        await broadcast_projects_list()
                asyncio.create_task(handle_delete_task())
            elif event_type == "SET_ACTIVE_PROJECT":
                async def handle_set_active():
                    name = event_data.get("name", "global")
                    await asyncio.to_thread(assistant.project_tracker.set_active_project, name)
                    await broadcast_projects_list()
                asyncio.create_task(handle_set_active())
            elif event_type == "SET_VISION_PROVIDER":
                async def handle_set_provider():
                    prov = event_data.get("provider", "gemini")
                    from memory.memory_manager import get_memory
                    await asyncio.to_thread(get_memory().preferences.set, "vision_provider", prov)
                    await manager.broadcast({
                        "event": "VISION_PROVIDER_CHANGED",
                        "data": {"provider": prov}
                    })
                asyncio.create_task(handle_set_provider())
            elif event_type == "CAPTURE_SCREEN_MANUALLY":
                async def handle_manual_capture():
                    q = event_data.get("question", "What is on my screen?")
                    ctype = event_data.get("capture_type", "primary")
                    bbox = event_data.get("bbox", None)
                    if isinstance(bbox, list):
                        bbox = tuple(bbox)
                    from core.vision_manager import get_vision_manager
                    vision_mgr = get_vision_manager()
                    try:
                        from memory.memory_manager import get_memory
                        pref_provider = get_memory().preferences.get("vision_provider")
                        if pref_provider:
                            vision_mgr.set_provider(pref_provider)
                    except Exception:
                        pass
                    await asyncio.to_thread(vision_mgr.capture_and_analyze, q, ctype, bbox)
                asyncio.create_task(handle_manual_capture())
                    
    except WebSocketDisconnect:
        logger.info("[WS] Client disconnected via WebSocketDisconnect.")
    except Exception as e:
        logger.error(f"[WS] Connection error or client disconnected: {e}")
    finally:
        manager.disconnect(websocket)
        if len(manager.active_connections) == 0:
            emit_event("IDLE")
