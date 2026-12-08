# Phase 9R-C3 Execution Report Hardening

**Phase:** 9R-C3
**Date:** 2026-11-26
**Work Package:** WP4

---

## 1. Problem Statement

Prior to 9R-C3, `StepExecutionReport` passed verification state through `metadata["tool_verified"]` and `metadata["tool_message"]`. This allowed any caller to forge verification status by supplying `metadata={"tool_verified": True}` in `StepExecutionRequest`. The `ThreadPoolExecutor` in `PydanticAIExecutionAgent._select_tool_via_model` was also unbounded — no timeout enforcement.

---

## 2. Changes to `contracts/agents/execution.py`

### 2.1 `StepExecutionRequest.metadata` Guard

A `@model_validator(mode="before")` rejects any `StepExecutionRequest` whose `metadata` dict contains forbidden verification keys:

```python
FORBIDDEN_METADATA_KEYS = frozenset({
    "bypass_approval", "confirmed", "_confirmed", "approved",
    "is_confirmed", "tool_verified", "tool_reported_verified",
})
```

If any forbidden key is present, a `ValidationError` is raised at construction time — the request never reaches the tool layer.

**Verified by tests:**
- `test_step_execution_request_rejects_tool_verified_in_metadata` ✅
- `test_step_execution_request_rejects_bypass_approval_in_metadata` ✅
- `test_step_execution_request_rejects_confirmed_in_metadata` ✅
- `test_step_execution_request_accepts_non_forged_metadata` ✅

### 2.2 Typed Fields on `StepExecutionReport`

New typed fields replace arbitrary metadata:

```python
tool_reported_verified: bool = Field(
    default=False,
    description="Tool self-reported verified status (read-only outcome field; not set by callers)"
)
tool_summary: Optional[str] = Field(
    default=None,
    description="Human-readable tool outcome message"
)
```

**`from_action_result()` updated:**
- Strips `tool_verified`, `tool_reported_verified`, `tool_message` from `meta_out`.
- Sets `tool_reported_verified=bool(action_result.get("verified", False))` when `outcome == SUCCEEDED`.
- Sets `tool_summary=str(raw_message) if raw_message else None`.

**`to_action_result()` updated:**
- Uses `self.tool_reported_verified` and `self.tool_summary` instead of `metadata.get(...)`.

**Verified by tests:**
- `test_step_execution_report_typed_fields_roundtrip` ✅ (verified=True → tool_reported_verified=True, tool_summary="done")
- `test_step_execution_report_unverified_roundtrip` ✅ (verified=False → tool_reported_verified=False, tool_summary=None)

---

## 3. Changes to `execution/agents/execution_agent.py`

### 3.1 Bounded ThreadPoolExecutor

**Before:**
```python
with ThreadPoolExecutor(max_workers=1) as pool:
    result = pool.submit(sync_call).result()  # No timeout
```

**After:**
```python
pool = ThreadPoolExecutor(max_workers=1)
future = pool.submit(sync_call)
try:
    result = future.result(timeout=timeout_s)
except TimeoutError:
    future.cancel()
    pool.shutdown(wait=False, cancel_futures=True)
    raise TimeoutError(f"Tool {tool_name} timed out after {timeout_s}s")
finally:
    pool.shutdown(wait=False)
```

`timeout_s` is computed as `max(1.0, float(getattr(request, "timeout_seconds", 30.0) or 30.0))` (1.0s minimum floor, 30.0s fallback when unset). When elapsed, `future.cancel()` and `pool.shutdown(wait=False, cancel_futures=True)` prevent worker leaks and raise `TimeoutError`.

### 3.2 Typed Fields in Success Path

```python
# Before:
success_meta["tool_verified"] = raw_result.get("verified", False)
success_meta["tool_message"] = str(raw_msg) if raw_msg else None

# After:
tool_reported_verified = bool(raw_result.get("verified", False))
tool_summary = str(raw_msg) if raw_msg else None
# ... StepExecutionReport constructed with typed fields
```

---

## 4. Security Impact

| Threat | Before | After |
|--------|--------|-------|
| Caller forges `tool_verified=True` in metadata | No guard — metadata passed through | ValidationError at request construction |
| Tool times out but executor hangs | Unbounded executor; could hang indefinitely | TimeoutError after `timeout_s`; pool cancelled |
| Tool self-reports verified in metadata | Arbitrary string key could be forged | Typed `tool_reported_verified: bool` field; not settable via metadata |
