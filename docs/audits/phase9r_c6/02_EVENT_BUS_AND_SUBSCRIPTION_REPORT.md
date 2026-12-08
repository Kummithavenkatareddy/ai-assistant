# Phase 9R-C6: Canonical EventBus & Subscription Architecture Report

**Phase:** `9R-C6` — Canonical Events, Telemetry, State Projections & Runtime Observability Consolidation  
**Authoritative Module:** `events/bus.py` (`EventBus`)  
**Compatibility Shim:** `core/event_bus.py` (zero-logic re-export shim pending `9R-C9` deletion)

---

## 1. Consolidation Summary

Phase `9R-C6` relocated operational event publication from `core/event_bus.py` to the dedicated canonical `events/` package:

- `events/bus.py`: Sole authoritative `EventBus` class definition (`test_dependency_direction_phase9r_c6_boundaries` enforces uniqueness across all non-test Python files).
- `core/event_bus.py`: Replaced with a zero-logic re-export shim forwarding `EventBus`, `MAX_SUBSCRIBERS_PER_TOPIC`, `SubscriptionRecord`, `event_bus_scope`, `get_event_bus`, `set_event_bus`, and `reset_event_bus`.
- `bootstrap/composition.py` & `bootstrap/lifecycle.py`: `AppRuntime` now owns an explicit `event_bus: EventBus` instance (`build_runtime` wires non-isolated `set_event_bus(event_bus)` and isolated runtimes keep private buses; `shutdown()` clears subscriptions and marks the runtime bus shut down).
- **40 non-shim production modules** were migrated directly from `core.event_bus` / `core.events` / `core.user_event_stream` to `events.bus`, `events.state`, and `events.user_stream`.

## 2. Structural Guarantees in `events/bus.py`

| Guarantee | Mechanism | Verified Evidence |
|---|---|---|
| Bounded subscriber growth | `MAX_SUBSCRIBERS_PER_TOPIC = 256` (minimum floor `8` on custom instances); raises `RuntimeError` fail-closed when exceeded | `test_event_bus_bounds_dedup_owner_cleanup_error_isolation_and_concurrency` |
| Duplicate listener suppression | `subscribe()` scans the topic bucket and returns existing `subscription_id` if `existing.callback == callback` | `events/bus.py:66-68` |
| Explicit lifecycle handles & owner cleanup | Returns `sub_<hex>` `SubscriptionRecord`; supports `unsubscribe_by_id()`, `unsubscribe_owner(owner_id)`, and `unsubscribe_all()` | `events/bus.py:101-140` |
| Subscriber error isolation | Each callback executes inside `try ... except Exception:` tracking `_subscriber_error_count` without halting subsequent listeners | `events/bus.py:181-190` |
| Monotonic event sequence numbers | Thread-safe `_seq_counter` under `RLock` returned by `publish()` and `next_sequence_number()` | `events/bus.py:141-190` |
| Multi-runtime ContextVar isolation | `event_bus_scope(bus)` (`ContextVar` `_SCOPED_EVENT_BUS`) lets `get_event_bus()` resolve runtime-local buses cleanly | `events/bus.py:197-218` |
| Acyclic dependency boundary | Uses `logging.getLogger("sam")` and imports zero `orchestration/`, `agents/`, `execution/`, `security/`, `persistence/`, `server/`, `core/` modules | `test_dependency_cycle_scc_baseline_does_not_grow`, `test_dependency_direction_phase9r_c6_boundaries` |
