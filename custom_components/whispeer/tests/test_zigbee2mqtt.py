from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from whispeer import learn_from_zigbee2mqtt as z2m
from whispeer.learn_provider import LearnSession

TOPIC = "zigbee2mqtt/IR Bench"
EMITTER = {
    "entity_id": "sensor.ir_bench_learned_ir_code",
    "source": "zigbee2mqtt",
    "ieee": "0x00000000000000a1",
    "mqtt_topic": TOPIC,
}


class FakeStates:
    def __init__(self, values: dict[str, str]) -> None:
        self._values = values

    def get(self, entity_id: str):
        value = self._values.get(entity_id)
        return SimpleNamespace(state=value) if value is not None else None


class FakeMqtt:
    """Records publishes and lets the test push messages to subscribers."""

    def __init__(self) -> None:
        self.published: list[tuple[str, dict]] = []
        self.subscribers: dict[str, list] = {}
        self.unsubscribed = 0
        self.on_publish = None

    async def publish(self, hass, topic: str, payload: str) -> None:
        self.published.append((topic, json.loads(payload)))
        if self.on_publish:
            self.on_publish(topic, json.loads(payload))

    async def subscribe(self, hass, topic: str, callback):
        self.subscribers.setdefault(topic, []).append(callback)

        def _unsubscribe() -> None:
            self.unsubscribed += 1

        return _unsubscribe

    def deliver(self, topic: str, payload: dict, *, retain: bool = False) -> None:
        message = SimpleNamespace(payload=json.dumps(payload), retain=retain)
        for callback in self.subscribers.get(topic, []):
            callback(message)


@pytest.fixture
def no_registry(monkeypatch):
    monkeypatch.setattr(z2m, "discover_emitters", lambda hass, base_topic="": [])


def _provider(mqtt: FakeMqtt, states: dict[str, str], timeout: float = 1.0):
    hass = SimpleNamespace(states=FakeStates(states), data={})
    return z2m.Zigbee2MqttLearnProvider(
        hass, publish=mqtt.publish, subscribe=mqtt.subscribe, timeout=timeout
    )


@pytest.mark.backend
@pytest.mark.whispeer_title(
    "Learns an IR code over Zigbee2MQTT, ignoring retained and repeated stale codes."
)
def test_learn_completes_with_new_code_only(no_registry) -> None:
    mqtt = FakeMqtt()

    def _respond(topic: str, payload: dict) -> None:
        assert topic == f"{TOPIC}/set"
        assert payload == {"learn_ir_code": "ON"}
        mqtt.deliver(TOPIC, {"learned_ir_code": "NEW"}, retain=True)
        mqtt.deliver(TOPIC, {"learned_ir_code": "OLD", "temperature": 24})
        mqtt.deliver(TOPIC, {"learned_ir_code": "NEW", "temperature": 24})

    mqtt.on_publish = _respond
    provider = _provider(mqtt, {EMITTER["entity_id"]: "OLD"})
    session = LearnSession("s1", "ir", EMITTER["entity_id"])

    asyncio.run(provider.start(session, EMITTER))

    assert session.status == "completed"
    assert session.command_data == "NEW"
    assert mqtt.unsubscribed == 1


@pytest.mark.backend
@pytest.mark.whispeer_title("Times out a Zigbee2MQTT learn session when no new code arrives.")
def test_learn_times_out_without_new_code(no_registry) -> None:
    mqtt = FakeMqtt()
    mqtt.on_publish = lambda topic, payload: mqtt.deliver(TOPIC, {"learned_ir_code": "OLD"})
    provider = _provider(mqtt, {EMITTER["entity_id"]: "OLD"}, timeout=0.05)
    session = LearnSession("s2", "ir", EMITTER["entity_id"])

    asyncio.run(provider.start(session, EMITTER))

    assert session.status == "timeout"
    assert mqtt.unsubscribed == 1


@pytest.mark.backend
@pytest.mark.whispeer_title("Sends a stored code with ir_code_to_send on the emitter /set topic.")
def test_send_publishes_ir_code(no_registry) -> None:
    mqtt = FakeMqtt()
    provider = _provider(mqtt, {})

    assert asyncio.run(provider.send_command(EMITTER, "CODE123")) is True
    assert mqtt.published == [(f"{TOPIC}/set", {"ir_code_to_send": "CODE123"})]


@pytest.mark.backend
@pytest.mark.whispeer_title("Prefers the live registry topic so renamed Zigbee2MQTT devices keep working.")
def test_resolve_topic_prefers_registry(monkeypatch) -> None:
    monkeypatch.setattr(
        z2m,
        "discover_emitters",
        lambda hass, base_topic="": [
            {**EMITTER, "mqtt_topic": "zigbee2mqtt/Renamed IR"}
        ],
    )
    assert z2m.resolve_topic(None, {"ieee": EMITTER["ieee"], "mqtt_topic": TOPIC}) == (
        "zigbee2mqtt/Renamed IR"
    )
    monkeypatch.setattr(z2m, "discover_emitters", lambda hass, base_topic="": [])
    assert z2m.resolve_topic(None, EMITTER) == TOPIC


@pytest.mark.backend
@pytest.mark.whispeer_title(
    "Accepts the same code learned twice when learned_ir_timings carries a fresh timestamp."
)
def test_learn_accepts_repeated_code_with_fresh_timestamp(no_registry) -> None:
    import time

    mqtt = FakeMqtt()

    def _respond(topic: str, payload: dict) -> None:
        now_ms = int(time.time() * 1000)
        # Periodic report after wake-up: old code, no timings stamp.
        mqtt.deliver(TOPIC, {"learned_ir_code": "SAME", "learned_ir_timings": ""})
        # Stale stamp from the previous learn.
        mqtt.deliver(
            TOPIC,
            {"learned_ir_code": "SAME", "learned_ir_timings": {"timestamp": now_ms - 60_000}},
        )
        # Fresh learn result with the identical code.
        mqtt.deliver(
            TOPIC,
            {"learned_ir_code": "SAME", "learned_ir_timings": {"timestamp": now_ms}},
        )

    mqtt.on_publish = _respond
    provider = _provider(mqtt, {EMITTER["entity_id"]: "SAME"})
    session = LearnSession("s3", "ir", EMITTER["entity_id"])

    asyncio.run(provider.start(session, EMITTER))

    assert session.status == "completed"
    assert session.command_data == "SAME"


@pytest.mark.backend
@pytest.mark.whispeer_title("Ignores repeated state reports that only echo the previous learned code.")
def test_is_new_learn_result_rules() -> None:
    started = 1_000_000.0
    assert not z2m.is_new_learn_result("A", None, baseline="A", started_ms=started)
    assert z2m.is_new_learn_result("B", None, baseline="A", started_ms=started)
    assert z2m.is_new_learn_result("A", 1_000_500, baseline="A", started_ms=started)
    assert not z2m.is_new_learn_result("B", 900_000, baseline="A", started_ms=started)
    assert not z2m.is_new_learn_result(None, 1_000_500, baseline="A", started_ms=started)
