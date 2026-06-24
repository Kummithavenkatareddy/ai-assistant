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
        
    # 4. Ollama check
    try:
        resp = requests.get("http://localhost:11434", timeout=2)
        if resp.status_code == 200:
            services["ollama"] = "ok"
        else:
            services["ollama"] = f"status {resp.status_code}"
            warnings.append(f"Ollama returned status {resp.status_code}")
    except Exception as exc:
        services["ollama"] = "offline"
        warnings.append("Ollama is offline (local Llama 3 unavailable).")

    # 5. Gemini check
    api_key = os.getenv("GEMINI_API_KEY")
    if api_key:
        services["gemini"] = "ok"
    else:
        services["gemini"] = "missing_key"
        warnings.append("GEMINI_API_KEY is not set in .env.")

    # Determine state
    if errors:
        status = "FAILED"
    elif warnings:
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
    
    health_report.update({
        "wakeword_running": wakeword_running,
        "microphone_available": microphone_available,
        "audio_frames_received": events.audio_frames_received,
        "vad_active": events.vad_active,
        "websocket_connected": websocket_connected
    })
    
    return health_report

@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await manager.connect(websocket)
    
    if len(manager.active_connections) == 1:
        assistant.start()
        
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
                    
    except WebSocketDisconnect:
        logger.info("[WS] Client disconnected via WebSocketDisconnect.")
    except Exception as e:
        logger.error(f"[WS] Connection error or client disconnected: {e}")
    finally:
        manager.disconnect(websocket)
        if len(manager.active_connections) == 0:
            assistant.stop()
