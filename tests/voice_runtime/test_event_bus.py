"""
Tests for UIEventBus and Event definitions.
"""

import time
import pytest
from ui.events.event_bus import UIEventBus, get_ui_event_bus
from ui.events.events import EventType, UIEvent


def test_event_bus_publish_subscribe():
    bus = UIEventBus()
    received = []

    def on_tts_start(etype, data):
        received.append((etype, data))

    bus.subscribe(EventType.TTS_STARTED.value, on_tts_start)
    bus.publish(EventType.TTS_STARTED.value, {"request_id": "TEST-1", "state": "SYNTHESIZING"})

    assert len(received) == 1
    assert received[0][0] == EventType.TTS_STARTED.value
    assert received[0][1]["request_id"] == "TEST-1"


def test_event_bus_wildcard():
    bus = UIEventBus()
    all_events = []

    bus.subscribe("*", lambda et, ed: all_events.append(et))
    bus.publish("CUSTOM_EVENT_1", {"a": 1})
    bus.publish("CUSTOM_EVENT_2", {"b": 2})

    assert len(all_events) == 2
    assert "CUSTOM_EVENT_1" in all_events
    assert "CUSTOM_EVENT_2" in all_events


def test_event_bus_unsubscribe():
    bus = UIEventBus()
    count = [0]

    def handler(et, data):
        count[0] += 1

    bus.subscribe("TEST_EVENT", handler)
    bus.publish("TEST_EVENT")
    assert count[0] == 1

    bus.unsubscribe("TEST_EVENT", handler)
    bus.publish("TEST_EVENT")
    assert count[0] == 1
