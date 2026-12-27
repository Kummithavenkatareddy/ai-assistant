# Phase V3-C.1 — 05. Dashboard Authentication and Sync

## 1. Root Cause of `Offline / Connection lost` (`Invalid or missing session token`)

`frontend/src/services/api.ts:10–35` previously only retrieved the backend session token inside Tauri (`isTauri() ? getNativeSessionToken() : null`). When opened in a regular Windows browser from the PySide6 floating dock or system tray:
- `sessionToken` remained `null`.
- Every REST request failed HTTP `401` and every WebSocket handshake failed close code `4001`.

## 2. Secure Loopback Bootstrap Implemented (Zero Token in URL Query or JS Bundle)

1. **`POST /api/auth/bootstrap-issue` (`server/router.py`):**
   - Authenticated with `Depends(verify_token)` (called ONLY by `ui/launcher.py`).
   - Issues a single-use, 30-second TTL random code (`secrets.token_urlsafe(24)`).
2. **URL Fragment Delivery (`ui/launcher.py:_open_dashboard`):**
   - Opens `f"{live_url}/#bootstrap={code}"`. URL fragments (`#...`) are **never** sent to HTTP servers or logged in access logs.
3. **`POST /api/auth/bootstrap-exchange` (`server/router.py`):**
   - Loopback-only (`127.0.0.1`, `localhost`, `::1`, `testclient`).
   - Atomically pops and deletes the single-use code (replay returns HTTP `401`).
   - Returns `{ "token": active_session_token }` in JSON body.
4. **`frontend/src/services/api.ts:ensureApiReady()`:**
   - Immediately strips `#bootstrap=<code>` via `history.replaceState(...)`.
   - Exchanges code via `POST /api/auth/bootstrap-exchange`, stores token in memory + tab-scoped `sessionStorage` (never `localStorage`), and passes it to `webSocketService.setSessionToken(token)`.
   - `websocketService.ts:183` pauses reconnect loops on `4001` (`AUTH_FAILED`) and displays an actionable banner instructing the owner to open the dashboard from the SAM tray/dock.

Verified by `tests/ui/test_v3c1_fixes.py::test_dashboard_bootstrap_code_single_use_and_auth_enforced`: unauthenticated issue → `401`, valid issue + first exchange → `200`, replay → `401`.
