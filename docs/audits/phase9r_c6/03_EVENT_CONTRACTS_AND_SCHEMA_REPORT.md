# Phase 9R-C6: Neutral Event Contracts & Schema Report

**Phase:** `9R-C6`  
**Authoritative Contract Module:** `contracts/events.py`

---

## 1. Design Principle

`contracts/events.py` establishes pure runtime-neutral dataclasses and enumerations for operational notifications and read-only runtime projections without importing `events/`, `execution/`, `security/`, `persistence/`, `orchestration/`, `agents/`, `core/`, or `server/`.

## 2. Exported Contracts

### 2.1 `EventCategory` (`str, Enum`)
Semantic classification separating operational observability from durable security audit and persistence:
- `OPERATIONAL`
- `TASK_LIFECYCLE`
- `SECURITY_AUDIT`
- `TELEMETRY`
- `PROJECTION`
- `TRANSPORT`

### 2.2 `EventEnvelope` (`@dataclass(frozen=True)`)
Immutable correlation envelope for operational notifications:
- Identity/ordering: `event_id`, `schema_version` (`"1.0"`), `sequence_number`, `timestamp_utc`, `monotonic_ns`
- Ownership/classification: `category: EventCategory`, `source_component`
- Execution/turn correlation: `session_id`, `turn_id`, `task_id`, `parent_task_id`, `plan_id`, `plan_version`, `step_id`, `attempt_id`, `correlation_id`, `causation_id`, `task_version`
- Payload serialization: `to_dict()` returns a plain JSON-friendly dictionary copy.

### 2.3 `TaskActivityProjection` (`@dataclass(frozen=True)`)
Read-only summary structure produced by `events.projections.tasks.project_task_summary()`:
- Core fields: `task_id`, `session_id`, `goal`, `status`, `active_agent`, `active_tool`
- Timing/versioning: `created_at`, `updated_at`, `completed_at`, `duration_seconds`, `task_version`, `context_version`
- UI presentation fields: `parent_task_id`, `correlation_id`, `activity_phase`, `activity_summary`, `step_index`, `step_count`, `verification_state`

### 2.4 `RuntimeReadinessProjection` (`@dataclass(frozen=True)`)
Read-only multi-dimension readiness snapshot produced by `events.projections.runtime.project_runtime_readiness()`:
- Lifecycle flags: `execution_ready`, `runtime_started`, `runtime_shutdown`, `scheduler_ready`, `event_bus_ready`
- Independent runtime state dimensions: `system_state`, `voice_input_state`, `speech_playback_state`, `conversation_state`
- Work counts & diagnostics: `active_tasks_count`, `pending_approvals_count`, `vad_active`, `audio_frames_received`, `degraded_reasons`

## 3. Purity Verification
- Verified by `test_dependency_direction_contracts_are_runtime_neutral()` in `tests/architecture/test_architecture_rules.py` (0 top-level and 0 lazy runtime imports inside `contracts/`).
- `build_packaging/sam-backend.spec` includes `contracts.events` in `hidden_imports`.
