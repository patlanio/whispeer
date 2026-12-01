from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "mqtt_dev.py"
_spec = importlib.util.spec_from_file_location("mqtt_dev", SCRIPT)
mqtt_dev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mqtt_dev)

DEVICES = [
    {"friendly_name": "Coordinator", "ieee_address": "0x01", "definition": None},
    {
        "friendly_name": "Kitchen light",
        "ieee_address": "0x02",
        "definition": {"exposes": [{"type": "light", "features": [{"property": "state"}]}]},
    },
    {
        "friendly_name": "Bedroom IR",
        "ieee_address": "0x03",
        "definition": {
            "model": "ZG-IR01",
            "vendor": "HOBEIAN",
            "exposes": [{"property": "learned_ir_code"}, {"property": "ir_code_to_send"}],
        },
    },
]


@pytest.mark.backend
@pytest.mark.whispeer_title("Selects only Zigbee2MQTT devices that expose IR learn/send properties.")
def test_find_ir_emitters_filters_by_exposes() -> None:
    emitters = mqtt_dev.find_ir_emitters(DEVICES)
    assert [item["ieee"] for item in emitters] == ["0x03"]
    assert mqtt_dev.find_ir_emitters(DEVICES, {"0x99"}) == []
    assert len(mqtt_dev.find_ir_emitters(DEVICES, {"bedroom ir"})) == 1


@pytest.mark.backend
@pytest.mark.whispeer_title(
    "Bridges only the IR emitter topics: discovery/state in, /set out, never bridge requests."
)
def test_bridge_config_is_an_allow_list() -> None:
    config = mqtt_dev.build_config(
        upstream_host="192.168.1.4", emitters=mqtt_dev.find_ir_emitters(DEVICES)
    )
    topic_lines = [line for line in config.splitlines() if line.startswith("topic ")]
    assert "topic homeassistant/+/0x03/# in 0" in topic_lines
    assert "topic zigbee2mqtt/bridge/state in 0" in topic_lines
    assert [line for line in topic_lines if line.endswith(" out 0")] == [
        'topic "zigbee2mqtt/Bedroom IR/set/#" out 0',
    ]
    assert "Kitchen light" not in config
    assert "bridge/request" not in config
    assert "notifications false" in config


@pytest.mark.backend
@pytest.mark.whispeer_title("Writes a plain local broker config when no upstream is configured.")
def test_config_without_upstream_has_no_bridge() -> None:
    config = mqtt_dev.build_config(emitters=mqtt_dev.find_ir_emitters(DEVICES))
    assert "connection" not in config
    assert "listener 1883" in config


@pytest.mark.backend
@pytest.mark.whispeer_title(
    "Caches bridged IR emitter discovery with real names and IEEE addresses anonymized."
)
def test_capture_anonymizes_identity() -> None:
    dump = "\n".join(
        [
            'homeassistant/sensor/0x03/learned_ir_code/config {"name":null,"unique_id":"0x03_learned_ir_code_zigbee2mqtt","state_topic":"zigbee2mqtt/Bedroom IR","default_entity_id":"sensor.bedroom_ir_learned_ir_code","device":{"identifiers":["zigbee2mqtt_0x03"],"via_device":"zigbee2mqtt_bridge_0x3333cccc4444dddd"}}',
            'homeassistant/light/0x02/light/config {"name":"Kitchen light"}',
        ]
    )
    devices = [dict(item) for item in DEVICES]
    devices[2] = {**devices[2], "ieee_address": "0x1111aaaa2222bbbb"}
    dump = dump.replace("0x03", "0x1111aaaa2222bbbb")

    cache = mqtt_dev.build_cache(devices, mqtt_dev.parse_dump(dump))
    text = str(cache)

    assert [device["friendly_name"] for device in cache["devices"]] == ["IR Emitter 1"]
    for real in ("Bedroom IR", "bedroom_ir", "0x1111aaaa2222bbbb", "0x3333cccc4444dddd", "Kitchen"):
        assert real not in text
    topic = next(iter(cache["devices"][0]["discovery"]))
    assert topic == "homeassistant/sensor/0x0000000000000001/learned_ir_code/config"

    kept = mqtt_dev.build_cache(devices, mqtt_dev.parse_dump(dump), keep_identity=True)
    assert kept["devices"][0]["friendly_name"] == "Bedroom IR"
