# Phase V4.3 — Dashboard Connectivity & State Sync

**Status:** WebSocket auth race and client-role separation fixed; `frontend/dist` rebuilt cleanly (`3.49s`). Live tray-open verification pending next owner launch.

---

## 1. Root Causes Found

1. **WebSocket Auth Race (`frontend/src/hooks/useWebSocket.ts`):**
   - `useWebSocket()` called `webSocketService.connect()` immediately on mount **before** `App.tsx`'s `await ensureApiReady()` completed the `#bootstrap=<code>` → `sessionToken` exchange.
   - The browser opened `ws://127.0.0.1:8765/ws` with `token=null`, received close code `4001` (`AUTH_FAILED`), and stayed disconnected.
2. **Missing Client-Role Separation (`server/app.py`, `server/ws.py`, `ui/floating_dock.py`, `frontend/src/services/websocketService.ts`):**
   - Neither dock nor dashboard passed a `client_role` query parameter.
   - `WebSocketConnectionManager.has_active_clients()` treated React dashboard tabs identically to audio-owning dock clients.

## 2. Fixes Applied

- [useWebSocket.ts](file:///c:/Users/kvred/projects/ai-assistant/frontend/src/hooks/useWebSocket.ts): awaits `ensureApiReady()` before calling `webSocketService.connect()` (eliminating the `token=null` `4001` race).
- [websocketService.ts](file:///c:/Users/kvred/projects/ai-assistant/frontend/src/services/websocketService.ts): appends `client_role=dashboard` alongside `token` using `URLSearchParams`.
- [floating_dock.py](file:///c:/Users/kvred/projects/ai-assistant/ui/floating_dock.py): appends `client_role=dock` on dock WebSocket connect.
- [app.py](file:///c:/Users/kvred/projects/ai-assistant/server/app.py) & [ws.py](file:///c:/Users/kvred/projects/ai-assistant/server/ws.py):
  - Accepts `client_role` query param (`dock` | `dashboard` | `client`), tracks `_client_roles`, cleans up on disconnect.
  - Added `has_active_audio_clients()` (excludes `dashboard` tabs) and wired `register_audio_egress_handler(has_clients=self.has_active_audio_clients)` so opening/closing the React dashboard never claims microphone or speaker ownership.
- **Frontend build:** `npm run build` (`tsc && vite build`) succeeded in **`3.49s`** (exit `0`), updating `frontend/dist` served by `ui/launcher.py:ensure_dashboard_available()`.
- **Test verified:** `test_ws_manager_separates_dashboard_from_audio_clients` (**PASSED**).
