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

