"""Canonical Operational EventBus, Runtime State, Projections & Telemetry for SAM."""

from events.bus import (
    MAX_SUBSCRIBERS_PER_TOPIC,
    MAX_TOPICS,
    EventBus,
    SubscriptionRecord,
    event_bus_scope,
    get_event_bus,
    reset_event_bus,
    set_event_bus,
)
from events.state import RuntimeState, runtime_state_scope
from events.telemetry import (
    TelemetryCollector,
    get_telemetry_collector,
    redact_sensitive_fields,
    reset_telemetry_collector,
    telemetry_scope,
)

__all__ = [
    "EventBus",
    "MAX_SUBSCRIBERS_PER_TOPIC",
    "MAX_TOPICS",
    "RuntimeState",
    "SubscriptionRecord",
    "TelemetryCollector",
    "event_bus_scope",
    "get_event_bus",
    "get_telemetry_collector",
    "redact_sensitive_fields",
    "reset_event_bus",
    "reset_telemetry_collector",
    "runtime_state_scope",
    "set_event_bus",
    "telemetry_scope",
]
