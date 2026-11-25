"""
WebSocket Event Streamer & Command Handler for SAM Desktop Server.
Bridges central EventBus and user event streams directly to connected React clients.
"""

import json
import time
import uuid
import asyncio
import threading
from typing import Set, Dict, Any, Optional, List
from fastapi import WebSocket, WebSocketDisconnect
from logs.logger import logger
from core.event_bus import get_event_bus
from core.events import get_system_state
from core.unified_input_pipeline import get_unified_pipeline
from core.confirmation_manager import get_confirmation_manager
from core.pending_interaction import get_pending_interaction_manager
from server.auth import verify_ws_token


class WebSocketConnectionManager:
    """
    Manages active WebSocket connections from the Tauri/React desktop frontend.
    Bridges EventBus publications asynchronously to connected WebSockets.
    """

    def __init__(self):
        self._active_connections: Set[WebSocket] = set()
        self._connection_locks: Dict[WebSocket, asyncio.Lock] = {}
        self._client_sessions: Dict[WebSocket, str] = {}
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._event_bus_subscribed = False
        self._conversation_history: List[Dict[str, Any]] = []
        self._history_lock = threading.Lock()

    def has_active_clients(self) -> bool:
        """Returns True if at least one authenticated frontend WebSocket is connected."""
        return len(self._active_connections) > 0

    def set_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Sets the active asyncio event loop for thread-safe cross-thread dispatch."""
        self._loop = loop
        self._ensure_event_bus_subscription()

    def _ensure_event_bus_subscription(self) -> None:
        """Subscribes manager to central EventBus once."""
        if not self._event_bus_subscribed:
            try:
                bus = get_event_bus()
                bus.subscribe("*", self._on_event_bus_event)
                self._event_bus_subscribed = True
                logger.info("[WS_MANAGER] Subscribed to central EventBus.")
            except Exception as exc:
                logger.error(f"[WS_MANAGER] Failed subscribing to EventBus: {exc}")

    async def connect(self, websocket: WebSocket, token: Optional[str] = None) -> bool:
        """Accepts and registers a new WebSocket client if authenticated."""
        client_host = websocket.client.host if websocket.client else "unknown"
        if not verify_ws_token(token, client_host):
            await websocket.close(code=4001, reason="Unauthorized session token")
            return False

        await websocket.accept()
        self._active_connections.add(websocket)
        self._connection_locks[websocket] = asyncio.Lock()
        logger.info(f"[WS_MANAGER] Client connected ({client_host}). Active count: {len(self._active_connections)}")

        # Query current microphone status
        mic_status = {"status": "ON", "listening": True, "streaming": True}
        try:
            from services.audio.audio_input_runtime import get_audio_input_runtime
            air = get_audio_input_runtime()
            mic_status = {
                "status": "ON" if air.is_listening else ("MUTED" if air.is_running else "OFF"),
                "listening": air.is_listening,
                "streaming": air.is_running,
                "device_name": getattr(air, "_device_name", ""),
            }
        except Exception:
            pass

        # Send initial handshake state
        from core.task_state_store import get_task_state_store
        from server.task_presentation import task_summary
        from security.approval_manager import ApprovalManager, get_approval_manager
        store = get_task_state_store()
        task_snapshots = [task_summary(t, store.get_latest_task_plan(t.task_id) if t.status == "RUNNING" else None).model_dump() for t in
                          store.list_canonical_tasks(limit=10000)]
        pending_approvals_pub: List[Dict[str, Any]] = []
        try:
            am = get_approval_manager()
            am.expire_overdue_approvals()
            pending_approvals_pub = [
                ApprovalManager.to_public_approval_dict(r)
                for r in am.list_pending_approvals()
            ]
        except Exception:
            pass
        initial_state = {
            "type": "INITIAL_STATE",
            "state": get_system_state(),
            "tasks": task_snapshots,
            "pending_approvals": pending_approvals_pub,
            "mic_status": mic_status,
            "timestamp": time.time(),
            "time_str": time.strftime("%H:%M:%S"),
        }
        lock = self._connection_locks.get(websocket)
        if lock:
            async with lock:
                await websocket.send_text(json.dumps(initial_state))
        else:
            await websocket.send_text(json.dumps(initial_state))
        return True

    def disconnect(self, websocket: WebSocket) -> None:
        """Removes a disconnected client and cleans up ingress sessions."""
        self._active_connections.discard(websocket)
        self._connection_locks.pop(websocket, None)
        sess_id = self._client_sessions.pop(websocket, None)
        if sess_id:
            try:
                from server.audio_ingress import get_audio_ingress_gateway
                get_audio_ingress_gateway().stop_session(sess_id)
            except Exception:
                pass
        logger.info(f"[WS_MANAGER] Client disconnected. Active count: {len(self._active_connections)}")

    async def broadcast_bytes(self, data: bytes) -> None:
        """Broadcasts a binary frame (e.g. SAM2 audio egress chunk) to all connected clients."""
        if not self._active_connections:
            return

        dead_connections = set()
        for conn in list(self._active_connections):
            lock = self._connection_locks.get(conn)
            try:
                if lock:
                    async with lock:
                        await conn.send_bytes(data)
                else:
                    await conn.send_bytes(data)
            except Exception as e:
                logger.debug(f"[WS_MANAGER] Error sending bytes to client: {e}")
                dead_connections.add(conn)

        for dead in dead_connections:
            self._active_connections.discard(dead)
            self._connection_locks.pop(dead, None)
            self._client_sessions.pop(dead, None)

    async def broadcast(self, message: Dict[str, Any]) -> None:
        """Broadcasts a JSON message to all active clients with per-connection serialization."""
        if not self._active_connections:
            return

        text_data = json.dumps(message)
        dead_connections = set()

        for conn in list(self._active_connections):
            lock = self._connection_locks.get(conn)
            try:
                if lock:
                    async with lock:
                        await conn.send_text(text_data)
                else:
                    await conn.send_text(text_data)
            except Exception as e:
                logger.debug(f"[WS_MANAGER] Error sending to client: {e}")
                dead_connections.add(conn)

        for dead in dead_connections:
            self._active_connections.discard(dead)
            self._connection_locks.pop(dead, None)

    def _on_event_bus_event(self, event_type: str, data: Any) -> None:
        """
        Thread-safe callback invoked by EventBus on worker threads.
        Dispatches async broadcast onto the server's asyncio event loop.
        """
        if not self._active_connections or not self._loop:
            return

        payload = data if isinstance(data, dict) else {"raw": data}
        ts_str = time.strftime("%H:%M:%S")

        data_inner = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        task_id = (
            payload.get("task_id")
            or payload.get("goal_id")
            or data_inner.get("task_id")
            or data_inner.get("goal_id")
            or payload.get("request_id")
        )
        agent_id = payload.get("agent_id") or data_inner.get("agent_id")
        tool_name = payload.get("tool_name") or payload.get("action") or data_inner.get("action")
        attempt_id = payload.get("attempt_id") or data_inner.get("attempt_id")

        ev_id = payload.get("event_id") or f"ev_{int(time.time()*1000)}_{uuid.uuid4().hex[:6]}"

        message = {
            "type": event_type,
            "event_id": str(ev_id),
            "task_id": str(task_id) if task_id else None,
            "agent_id": str(agent_id) if agent_id else None,
            "tool_name": str(tool_name) if tool_name else None,
            "attempt_id": str(attempt_id) if attempt_id else None,
            "data": payload,
            "timestamp": time.time(),
            "time_str": ts_str,
        }

        # Normalize high-value UI events
        if task_id:
            from core.task_state_store import get_task_state_store
            from server.task_presentation import task_summary
            task = get_task_state_store().get_canonical_task(str(task_id))
            if task:
                message["task_snapshot"] = task_summary(task, get_task_state_store().get_latest_task_plan(task.task_id) if task.status == "RUNNING" else None).model_dump()

        if event_type == "AUDIO_LEVEL":
            lvl_source = payload.get("source") or data_inner.get("source") or "MIC"
            lvl = payload.get("level") if "level" in payload else data_inner.get("level", 0.0)
            rms = payload.get("rms") if "rms" in payload else data_inner.get("rms", 0.0)
            is_speech = payload.get("is_speech") if "is_speech" in payload else data_inner.get("is_speech", False)
            message["source"] = lvl_source
            message["level"] = float(lvl)
            message["rms"] = float(rms)
            message["is_speech"] = bool(is_speech)
            message["session_state"] = payload.get("state") or data_inner.get("state") or get_system_state()
        elif event_type == "SESSION_STATE_CHANGED":
            message["state"] = payload.get("state") or data_inner.get("state")
            message["previous_state"] = payload.get("previous_state") or data_inner.get("previous_state")
            message["session_id"] = payload.get("session_id") or data_inner.get("session_id")
        elif event_type in ("WAKE_WORD_DETECTED", "WAKE_CONFIRMED"):
            message["wake_word"] = payload.get("wake_word") or data_inner.get("wake_word") or "hey_sam"
        elif event_type == "GREETING":
            text = payload.get("text") or data_inner.get("text", "")
            message["type"] = "USER_EVENT"
            message["sub_type"] = "SAM_RESPONSE"
            message["content"] = text
            message["metadata"] = {"is_greeting": True, "source": "STARTUP"}
        elif event_type == "MIC_STATUS_CHANGED":
            message["status"] = payload.get("status") or data_inner.get("status", "ON")
            message["listening"] = payload.get("listening", True) if "listening" in payload else data_inner.get("listening", True)
            message["streaming"] = payload.get("streaming", True) if "streaming" in payload else data_inner.get("streaming", True)
            message["device_name"] = payload.get("device_name") or data_inner.get("device_name", "")
        elif event_type == "USER_EVENT":
            user_ev_type = str(payload.get("type", "")).upper()
            message["sub_type"] = user_ev_type
            message["content"] = payload.get("content", "")
            meta = payload.get("metadata", {}) if isinstance(payload.get("metadata"), dict) else {}
            message["metadata"] = meta
            if meta.get("client_message_id"):
                message["client_message_id"] = meta["client_message_id"]
        elif event_type.startswith("state:"):
            message["state"] = event_type.split(":", 1)[1]

        # Record conversation events in ring buffer for initial snapshot delivery
        if message.get("type") == "USER_EVENT":
            with self._history_lock:
                ev_id = message.get("event_id")
                client_id = message.get("client_message_id")
                dup = any(
                    (ev_id and m.get("event_id") == ev_id) or
                    (client_id and m.get("client_message_id") == client_id)
                    for m in self._conversation_history
                )
                if not dup:
                    self._conversation_history.append(dict(message))
                    if len(self._conversation_history) > 100:
                        self._conversation_history.pop(0)

        # Auto-persist task events to SQLite TaskStateStore if task_id is present
        if task_id and (
            event_type.startswith("TASK_")
            or event_type.startswith("TOOL_")
            or event_type.startswith("VERIFICATION_")
            or event_type in (
                "CONFIRMATION_REQUIRED",
                "EXECUTION_STARTED",
                "PLAN_CREATED",
                "DRIVER_STARTED",
                "DRIVER_COMPLETED",
                "ACTION_IN_PROGRESS",
                "WAITING_APPROVAL",
                "OUTCOME_UNKNOWN",
            )
        ):
            try:
                from core.task_state_store import get_task_state_store
                store = get_task_state_store()
                store.record_task_event(
                    task_id=str(task_id),
                    event_type=event_type,
                    execution_id=str(attempt_id or ""),
                    payload=payload,
                )
            except Exception:
                pass

        try:
            if self._loop.is_running():
                asyncio.run_coroutine_threadsafe(self.broadcast(message), self._loop)
        except Exception as exc:
            logger.debug(f"[WS_MANAGER] Cross-thread broadcast error: {exc}")

    async def handle_client_message(self, websocket: WebSocket, raw_text: str) -> None:
        """Parses and handles an incoming command or action from a connected React client."""
        try:
            msg = json.loads(raw_text)
        except Exception:
            logger.warning(f"[WS_MANAGER] Malformed client message: {raw_text[:100]}")
            await websocket.send_text(json.dumps({"type": "ERROR", "message": "Invalid JSON"}))
            return

        msg_type = msg.get("type", "").upper()

        if msg_type == "PING":
            lock = self._connection_locks.get(websocket)
            pong_msg = json.dumps({"type": "PONG", "timestamp": time.time()})
            if lock:
                async with lock:
                    await websocket.send_text(pong_msg)
            else:
                await websocket.send_text(pong_msg)
            return

        elif msg_type == "SUBMIT_COMMAND":
            text = (msg.get("text") or "").strip()
            if not text:
                return

            metadata = msg.get("metadata") or {}
            client_msg_id = msg.get("client_message_id") or metadata.get("client_message_id")
            if client_msg_id:
                metadata["client_message_id"] = client_msg_id
            metadata.setdefault("source", "REACT_DESKTOP")
            pipeline = get_unified_pipeline()
            req_id = pipeline.submit(source="TEXT", text=text, metadata=metadata)

            resp_payload = {
                "type": "COMMAND_ACCEPTED",
                "request_id": req_id,
                "text": text,
                "timestamp": time.time()
            }
            if client_msg_id:
                resp_payload["client_message_id"] = client_msg_id

            lock = self._connection_locks.get(websocket)
            if lock:
                async with lock:
                    await websocket.send_text(json.dumps(resp_payload))
            else:
                await websocket.send_text(json.dumps(resp_payload))

        elif msg_type == "RESOLVE_APPROVAL":
            decision = str(msg.get("decision", "")).upper().strip()
            conf_id = msg.get("confirmation_id")
            appr_id = msg.get("approval_id")
            user_id = msg.get("user_id", "desktop_user")
            session_id = msg.get("session_id")
            parent_task_id = msg.get("parent_task_id")
            plan_id = msg.get("plan_id")
            plan_version = msg.get("plan_version")
            approved_args = msg.get("approved_arguments")
            reason = msg.get("reason")

            if decision not in ("APPROVED", "REJECTED"):
                await websocket.send_text(json.dumps({
                    "type": "APPROVAL_ERROR",
                    "message": "Invalid decision. Must be APPROVED or REJECTED.",
                    "approval_id": appr_id,
                }))
                return

            cm = get_confirmation_manager()
            pending_conf = cm.get_pending()

            if not appr_id and conf_id and pending_conf and pending_conf.confirmation_id == conf_id:
                appr_id = pending_conf.approval_id
            if not appr_id and pending_conf:
                appr_id = pending_conf.approval_id

            if not appr_id and not conf_id:
                logger.info(f"[WS_MANAGER] No pending approval found to resolve (id={conf_id or appr_id}).")
                await websocket.send_text(json.dumps({
                    "type": "APPROVAL_ERROR",
                    "message": "No pending approval found on server.",
                    "approval_id": appr_id,
                }))
                return

            from core.orchestrator import get_orchestrator
            res = get_orchestrator().resolve_approval(
                decision=decision,
                approval_id=appr_id,
                confirmation_id=conf_id,
                user_id=user_id,
                session_id=session_id,
                parent_task_id=parent_task_id,
                plan_id=plan_id,
                plan_version=plan_version,
                approved_arguments=approved_args,
                approval_method="UI_BUTTON",
                reason=reason,
            )

            if not res.get("success") and not res.get("idempotent"):
                logger.warning(f"[WS_MANAGER] Failed to resolve approval via Orchestrator: {res.get('message')}")
                await websocket.send_text(json.dumps({
                    "type": "APPROVAL_ERROR",
                    "message": str(res.get("message") or "Approval resolution failed"),
                    "error_code": res.get("error_code"),
                    "approval_id": res.get("approval_id") or appr_id,
                }))
                return

            outcome = "CONFIRMED" if res.get("status") == "APPROVED" else str(res.get("status") or decision)
            ws_msg = {
                "type": "APPROVAL_RESOLVED",
                "outcome": outcome,
                "confirmation_id": conf_id,
                "approval_id": res.get("approval_id") or appr_id,
                "data": res,
                "timestamp": time.time(),
            }
            lock = self._connection_locks.get(websocket)
            if lock:
                async with lock:
                    await websocket.send_text(json.dumps(ws_msg))
            else:
                await websocket.send_text(json.dumps(ws_msg))
            await self.broadcast(ws_msg)

        elif msg_type == "CANCEL_TASK":
            task_id = str(msg.get("task_id") or "").strip()
            reason = msg.get("reason", "Cancelled by user via desktop UI")
            session_id = msg.get("session_id")
            from core.orchestrator import get_orchestrator
            res = get_orchestrator().cancel_task_detailed(
                task_id,
                reason=reason,
                session_id=session_id,
            )
            await websocket.send_text(json.dumps({
                "type": "TASK_CANCELLED",
                "task_id": task_id,
                "success": bool(res.get("success", False)),
                "status": res.get("status", "UNKNOWN"),
                "cancellation_state": res.get("cancellation_state", ""),
                "message": res.get("message", ""),
                "timestamp": time.time()
            }))

        elif msg_type == "CLIENT_READY":
            # 1. Release startup greeting if pending
            try:
                from services.assistant_manager import get_assistant_manager
                asst = get_assistant_manager()
                asst.release_initial_greeting(speak_tts=True)
            except Exception as e:
                logger.debug(f"[WS_MANAGER] release_initial_greeting notice: {e}")

            # 2. Get authoritative microphone status
            mic_status = {"status": "ON", "listening": True, "streaming": True, "device_name": ""}
            try:
                from services.audio.audio_input_runtime import get_audio_input_runtime
                air = get_audio_input_runtime()
                mic_status = {
                    "status": "ON" if air.is_listening else ("MUTED" if air.is_running else "OFF"),
                    "listening": air.is_listening,
                    "streaming": air.is_running,
                    "device_name": getattr(air, "_device_name", ""),
                }
            except Exception:
                pass

            # 3. Get pending approvals
            pending_approvals = []
            try:
                from security.approval_manager import get_approval_manager
                am = get_approval_manager()
                pending_approvals = am.get_pending_approvals()
            except Exception:
                pass

            # 4. Get conversation history snapshot
            with self._history_lock:
                conv_history = list(self._conversation_history)

            snapshot = {
                "type": "INITIAL_SNAPSHOT",
                "system_state": get_system_state(),
                "mic_status": mic_status,
                "conversation": conv_history,
                "pending_approvals": pending_approvals,
                "initial_greeting_released": True,
                "timestamp": time.time(),
            }
            lock = self._connection_locks.get(websocket)
            if lock:
                async with lock:
                    await websocket.send_text(json.dumps(snapshot))
            else:
                await websocket.send_text(json.dumps(snapshot))

        elif msg_type == "SET_MIC_LISTENING":
            enabled = bool(msg.get("enabled", True))
            mic_status = {"status": "ON" if enabled else "MUTED", "listening": enabled, "streaming": True, "device_name": ""}
            try:
                from services.audio.audio_input_runtime import get_audio_input_runtime
                air = get_audio_input_runtime()
                air.set_listening(enabled)
                mic_status = {
                    "status": "ON" if air.is_listening else ("MUTED" if air.is_running else "OFF"),
                    "listening": air.is_listening,
                    "streaming": air.is_running,
                    "device_name": getattr(air, "_device_name", ""),
                }
            except Exception as e:
                logger.warning(f"[WS_MANAGER] SET_MIC_LISTENING error: {e}")

            broadcast_msg = {
                "type": "MIC_STATUS_CHANGED",
                "status": mic_status["status"],
                "listening": mic_status["listening"],
                "streaming": mic_status["streaming"],
                "device_name": mic_status.get("device_name", ""),
                "timestamp": time.time(),
            }
            await self.broadcast(broadcast_msg)

        elif msg_type == "TOGGLE_MIC":
            mic_status = {"status": "ON", "listening": True, "streaming": True, "device_name": ""}
            try:
                from services.audio.audio_input_runtime import get_audio_input_runtime
                air = get_audio_input_runtime()
                air.toggle_listening()
                mic_status = {
                    "status": "ON" if air.is_listening else ("MUTED" if air.is_running else "OFF"),
                    "listening": air.is_listening,
                    "streaming": air.is_running,
                    "device_name": getattr(air, "_device_name", ""),
                }
            except Exception as e:
                logger.warning(f"[WS_MANAGER] TOGGLE_MIC error: {e}")

            broadcast_msg = {
                "type": "MIC_STATUS_CHANGED",
                "status": mic_status["status"],
                "listening": mic_status["listening"],
                "streaming": mic_status["streaming"],
                "device_name": mic_status.get("device_name", ""),
                "timestamp": time.time(),
            }
            await self.broadcast(broadcast_msg)

        elif msg_type == "AUDIO_SESSION_START":
            sess_id = msg.get("session_id") or f"sess_{uuid.uuid4().hex[:12]}"
            self._client_sessions[websocket] = sess_id
            try:
                from server.audio_ingress import get_audio_ingress_gateway
                gateway = get_audio_ingress_gateway()
                gateway.start_session(sess_id, client_id="desktop_frontend")
                ready_msg = {
                    "type": "AUDIO_SESSION_READY",
                    "session_id": sess_id,
                    "sample_rate": 16000,
                    "channels": 1,
                    "timestamp": time.time(),
                }
                lock = self._connection_locks.get(websocket)
                if lock:
                    async with lock:
                        await websocket.send_text(json.dumps(ready_msg))
                else:
                    await websocket.send_text(json.dumps(ready_msg))
            except Exception as e:
                logger.error(f"[WS_MANAGER] AUDIO_SESSION_START error: {e}")

        elif msg_type == "AUDIO_SESSION_STOP":
            sess_id = self._client_sessions.pop(websocket, None)
            if sess_id:
                try:
                    from server.audio_ingress import get_audio_ingress_gateway
                    gateway = get_audio_ingress_gateway()
                    gateway.stop_session(sess_id)
                except Exception:
                    pass

        elif msg_type == "PLAYBACK_STARTED":
            req_id = msg.get("request_id")
            try:
                from pipelines.voice.tts_runtime import get_tts_runtime
                tts = get_tts_runtime()
                if hasattr(tts, "on_client_playback_started"):
                    tts.on_client_playback_started(req_id)
            except Exception as e:
                logger.debug(f"[WS_MANAGER] PLAYBACK_STARTED notice: {e}")

        elif msg_type == "PLAYBACK_COMPLETED":
            req_id = msg.get("request_id")
            try:
                from pipelines.voice.tts_runtime import get_tts_runtime
                tts = get_tts_runtime()
                if hasattr(tts, "on_client_playback_completed"):
                    tts.on_client_playback_completed(req_id)
            except Exception as e:
                logger.debug(f"[WS_MANAGER] PLAYBACK_COMPLETED notice: {e}")

        elif msg_type == "PLAYBACK_INTERRUPTED":
            req_id = msg.get("request_id")
            try:
                from pipelines.voice.tts_runtime import get_tts_runtime
                tts = get_tts_runtime()
                if hasattr(tts, "on_client_playback_interrupted"):
                    tts.on_client_playback_interrupted(req_id)
            except Exception as e:
                logger.debug(f"[WS_MANAGER] PLAYBACK_INTERRUPTED notice: {e}")

    async def handle_client_binary(self, websocket: WebSocket, raw_bytes: bytes) -> None:
        """Handles incoming binary frame (e.g. SAM1 audio input frame from frontend)."""
        if len(raw_bytes) >= 4 and raw_bytes[:4] == b"SAM1":
            try:
                from server.audio_ingress import get_audio_ingress_gateway
                session_id = self._client_sessions.get(websocket)
                gateway = get_audio_ingress_gateway()
                success, err = gateway.process_binary_frame(raw_bytes, session_id=session_id)
                if not success and err:
                    logger.debug(f"[WS_MANAGER] Audio ingress frame rejected: {err}")
            except Exception as exc:
                logger.debug(f"[WS_MANAGER] Error processing client audio frame: {exc}")

    def send_tts_audio_sync(
        self,
        request_id: str,
        samples: Any,
        sample_rate: int = 24000,
        chunk_samples: int = 2400,
        should_abort: Optional[Any] = None,
    ) -> bool:
        """
        Thread-safe helper called by TTSRuntime worker thread.
        Sends TTS_AUDIO_START metadata, chunked binary SAM2 frames, and TTS_AUDIO_END.
        Stops immediately if should_abort() indicates this TTS generation was interrupted.
        """
        if not self._active_connections or not self._loop or not self._loop.is_running():
            return False
        if should_abort and should_abort():
            return False

        try:
            import numpy as np
            from services.audio.audio_protocol import pack_audio_output_chunk

            arr = np.asarray(samples)
            total_samples = len(arr)

            # 1. Start event
            start_msg = {
                "type": "TTS_AUDIO_START",
                "request_id": request_id,
                "sample_rate": sample_rate,
                "channels": 1,
                "encoding": "pcm_s16le",
                "total_samples": total_samples,
                "timestamp": time.time(),
            }
            asyncio.run_coroutine_threadsafe(self.broadcast(start_msg), self._loop)

            # 2. Chunked SAM2 frames
            idx = 0
            chunk_idx = 0
            while idx < total_samples:
                if should_abort and should_abort():
                    self.cancel_tts_audio_sync(request_id)
                    return False
                end_idx = min(idx + chunk_samples, total_samples)
                chunk_slice = arr[idx:end_idx]
                is_last = (end_idx >= total_samples)
                binary_chunk = pack_audio_output_chunk(
                    pcm=chunk_slice,
                    chunk_index=chunk_idx,
                    is_last=is_last,
                    sample_rate=sample_rate,
                    channels=1,
                    request_id=request_id,
                )
                asyncio.run_coroutine_threadsafe(self.broadcast_bytes(binary_chunk), self._loop)
                idx = end_idx
                chunk_idx += 1

            if should_abort and should_abort():
                self.cancel_tts_audio_sync(request_id)
                return False

            # 3. End event
            end_msg = {
                "type": "TTS_AUDIO_END",
                "request_id": request_id,
                "total_chunks": chunk_idx,
                "timestamp": time.time(),
            }
            asyncio.run_coroutine_threadsafe(self.broadcast(end_msg), self._loop)
            return True
        except Exception as exc:
            logger.error(f"[WS_MANAGER] Failed sending TTS audio to clients: {exc}")
            return False

    def cancel_tts_audio_sync(self, request_id: str) -> None:
        """Notifies clients to abort ongoing speech playback immediately."""
        if not self._active_connections or not self._loop or not self._loop.is_running():
            return
        cancel_msg = {
            "type": "TTS_AUDIO_CANCEL",
            "request_id": request_id,
            "timestamp": time.time(),
        }
        try:
            asyncio.run_coroutine_threadsafe(self.broadcast(cancel_msg), self._loop)
        except Exception as exc:
            logger.debug(f"[WS_MANAGER] Cancel TTS dispatch notice: {exc}")


# Singleton connection manager instance
ws_manager = WebSocketConnectionManager()

