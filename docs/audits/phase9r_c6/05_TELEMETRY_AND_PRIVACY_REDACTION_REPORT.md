# Phase 9R-C6: Bounded Telemetry & Privacy Redaction Report

**Phase:** `9R-C6`  
**Authoritative Module:** `events/telemetry.py` (`TelemetryCollector`, `redact_sensitive_fields`, `get_telemetry_collector`, `reset_telemetry_collector`)

---

## 1. Bounded Memory Guarantees

`TelemetryCollector` prevents unbounded memory growth over long-running desktop sessions:

- `max_samples_per_metric: int = 200` (clamped `>= 16`): each metric duration series uses `collections.deque(maxlen=self._max_samples)`.
- `max_sessions: int = 128` (clamped `>= 8`): bounded LRU-style eviction pops the oldest tracked session when capacity is exceeded.
- Aggregate `snapshot()` returns summary percentiles (`count`, `avg_ms`, `p95_ms`, `max_ms`), monotonic counters (`counters`), `tracked_sessions`, and `last_recovery`.

## 2. Recursive Secret & Payload Redaction

`redact_sensitive_fields(data, max_depth=5)` recursively traverses dictionaries, lists, and tuples before exposing diagnostics over REST, WebSocket, or recovery summaries:

- Explicit blocked keys: `token`, `auth_token`, `session_token`, `cookie`, `cookies`, `api_key`, `secret`, `password`, `authorization`, `raw_audio`, `pcm`, `prompt`, `full_prompt`, `message_body`.
- Substring key heuristic: any key containing `"secret"`, `"token"`, `"cookie"`, `"password"`, or `"api_key"` is masked to `"[REDACTED]"`.
- Recursion bounded by `max_depth=5` (`"[REDACTED_DEPTH]"`) and list slicing capped at 50 items per collection to prevent diagnostic bloat.

## 3. Transport & Recovery Integration

- `server/ws.py`: Redacts payloads via `redact_sensitive_fields()` prior to client broadcast and increments `ws_slow_client_timeouts`, `ws_dropped_events`, and `ws_duplicate_events_suppressed` counters on the canonical collector.
- `server/router.py` & `server/schemas.py`: `SystemTelemetryResponse` includes `telemetry: Dict[str, Any]` populated by `get_telemetry_collector().snapshot()` on `GET /api/system/telemetry`.
- `tests/conftest.py`: Calls `reset_telemetry_collector()` during per-test singleton teardown for deterministic test isolation.
