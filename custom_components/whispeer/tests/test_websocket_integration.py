from __future__ import annotations

import pytest


@pytest.mark.integration
@pytest.mark.whispeer_title(
    "Asserts the WebSocket 'get_state' response contains expected fields (enabled, journal, learning sessions, interfaces)."
)
def test_test_state_reports_expected_shape(
    whispeer_test_harness,
) -> None:
    state = whispeer_test_harness("whispeer/test/get_state")

    assert state["enabled"] is True
    assert state["journal_size"] == 0
    assert state["journal"] == []
    assert state["learning_sessions"] == []
    assert "interfaces" in state["config"]
    assert "send_command" in state["config"]


@pytest.mark.integration
@pytest.mark.whispeer_title(
    "Tests that the 'configure' command applies settings (interfaces, send_command), that the journal increases, and that 'reset' clears queues and config."
)
def test_test_commands_configure_and_reset_round_trip(
    whispeer_test_harness,
) -> None:
    configured = whispeer_test_harness(
        "whispeer/test/configure",
        config={
            "interfaces": {
                "rf": [
                    {
                        "label": "RM4 Test Bench",
                        "entity_id": "remote.rm4_test_bench",
                        "manufacturer": "Broadlink",
                    }
                ]
            },
            "send_command": {
                "enabled": True,
                "success": True,
                "match": {"command_name": "power"},
            },
        },
    )

    state = configured["state"]
    assert state["config"]["interfaces"]["rf"][0]["label"] == "RM4 Test Bench"
    assert state["config"]["interfaces"]["rf"][0]["entity_id"] == "remote.rm4_test_bench"
    assert state["config"]["send_command"]["enabled"] is True
    assert state["journal_size"] >= 1

    fetched = whispeer_test_harness("whispeer/test/get_state")
    assert fetched["config"]["interfaces"]["rf"][0]["manufacturer"] == "Broadlink"
    assert fetched["journal_size"] >= state["journal_size"]

    reset = whispeer_test_harness(
        "whispeer/test/reset",
        clear_config=True,
        clear_learning_sessions=True,
    )
    assert reset["cleared_learning_sessions"] == 0

    reset_state = reset["state"]
    assert reset_state["journal_size"] == 0
    assert reset_state["config"]["interfaces"] == {}
    assert reset_state["config"]["learn"]["queue"] == []
    assert reset_state["config"]["frequency"]["queue"] == []
    assert reset_state["config"]["send_command"]["enabled"] is False


def _running_container(name: str) -> bool:
    import subprocess

    result = subprocess.run(
        ["docker", "ps", "-q", "-f", f"name=^/{name}$"],
        capture_output=True,
        text=True,
        check=False,
    )
    return bool(result.stdout.strip())


def _read_retained(broker_container: str, topic: str) -> str:
    import subprocess

    result = subprocess.run(
        ["docker", "exec", broker_container, "mosquitto_sub", "-t", topic, "-C", "1", "-W", "3"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip()


@pytest.mark.integration
@pytest.mark.whispeer_title(
    "Learns and sends an IR code through a cached Zigbee2MQTT emitter replayed by the MQTT simulator."
)
def test_zigbee2mqtt_emitter_learn_and_send(
    whispeer_test_harness,
    whispeer_rspec_session,
) -> None:
    import os
    import time

    is_dev = whispeer_rspec_session.settings.container_name == "hass-dev"
    simulator = os.environ.get("WHISPEER_MQTT_SIM_CONTAINER") or (
        "mqtt-sim-dev" if is_dev else "mqtt-sim-test"
    )
    broker = os.environ.get("WHISPEER_MQTT_CONTAINER") or ("mqtt-dev" if is_dev else "mqtt-test")
    if not _running_container(simulator):
        pytest.skip(f"MQTT IR simulator '{simulator}' is not running (real emitters are not auto-tested).")

    emitters = []
    deadline = time.monotonic() + 15
    while not emitters and time.monotonic() < deadline:
        interfaces = whispeer_test_harness("whispeer/get_interfaces", device_type="ir")["interfaces"]
        emitters = [item for item in interfaces if item.get("source") == "zigbee2mqtt"]
        if not emitters:
            time.sleep(0.5)
    assert emitters, "The cached Zigbee2MQTT IR emitter was not discovered by Home Assistant."
    emitter = emitters[0]
    name = emitter["mqtt_topic"].split("/", 1)[1]

    started = whispeer_test_harness(
        "whispeer/prepare_to_learn", device_type="ir", emitter=emitter
    )
    assert started["status"] == "success", started
    session_id = started["session_id"]

    session = {}
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        sessions = whispeer_test_harness("whispeer/test/get_state")["learning_sessions"]
        session = next((item for item in sessions if item["session_id"] == session_id), {})
        if session.get("status") in ("completed", "error", "timeout"):
            break
        time.sleep(0.3)
    assert session.get("status") == "completed", session
    learned = session["command_data"]
    assert learned == _read_retained(broker, f"whispeer-sim/{name}/last_learned")

    sent = whispeer_test_harness(
        "whispeer/send_command",
        device_id="z2m_ir_check",
        device_type="ir",
        command_name="power",
        command_code=learned,
        emitter=emitter,
    )
    assert sent["status"] == "success", sent
    deadline = time.monotonic() + 5
    last_sent = ""
    while last_sent != learned and time.monotonic() < deadline:
        last_sent = _read_retained(broker, f"whispeer-sim/{name}/last_sent")
    assert last_sent == learned


@pytest.mark.integration
@pytest.mark.whispeer_title(
    "Cancels a running Zigbee2MQTT learn session and keeps it cancelled when the emitter answers late."
)
def test_cancel_learn_stops_zigbee2mqtt_session(
    whispeer_test_harness,
    whispeer_rspec_session,
) -> None:
    import os
    import time

    is_dev = whispeer_rspec_session.settings.container_name == "hass-dev"
    simulator = os.environ.get("WHISPEER_MQTT_SIM_CONTAINER") or (
        "mqtt-sim-dev" if is_dev else "mqtt-sim-test"
    )
    if not _running_container(simulator):
        pytest.skip(f"MQTT IR simulator '{simulator}' is not running.")

    interfaces = whispeer_test_harness("whispeer/get_interfaces", device_type="ir")["interfaces"]
    emitter = next(item for item in interfaces if item.get("source") == "zigbee2mqtt")
    session_id = whispeer_test_harness(
        "whispeer/prepare_to_learn", device_type="ir", emitter=emitter
    )["session_id"]

    cancelled = whispeer_test_harness("whispeer/cancel_learn", session_id=session_id)
    assert cancelled["status"] == "success", cancelled

    time.sleep(3.5)  # longer than cooldown + simulator learn delay
    sessions = whispeer_test_harness("whispeer/test/get_state")["learning_sessions"]
    session = next(item for item in sessions if item["session_id"] == session_id)
    assert session["status"] == "cancelled", session
    assert not session["command_data"]


@pytest.mark.integration
@pytest.mark.whispeer_title(
    "Editing a device refreshes its select options, adds/removes per-option buttons, and option buttons update the select."
)
def test_device_edit_refreshes_option_entities(whispeer_test_harness) -> None:
    import time

    whispeer_test_harness(
        "whispeer/test/configure",
        config={"send_command": {"enabled": True, "success": True}},
    )
    device = {
        "name": "Entity Sync Check",
        "type": "ir",
        "domain": "default",
        "commands": {"mode": {"type": "options", "values": {"1": "c1", "2": "c2"}}},
    }
    device_id = whispeer_test_harness("whispeer/add_device", device=device)["id"]

    def entities() -> dict[str, str]:
        entries = whispeer_test_harness("config/entity_registry/list")
        prefix = f"whispeer_{device_id}_"
        return {
            entry["unique_id"][len(prefix):]: entry["entity_id"]
            for entry in entries
            if (entry.get("unique_id") or "").startswith(prefix)
        }

    def state(entity_id: str) -> dict:
        states = whispeer_test_harness("get_states")
        return next((item for item in states if item["entity_id"] == entity_id), {})

    def wait_for(predicate, message: str) -> None:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.3)
        raise AssertionError(message)

    try:
        wait_for(lambda: {"mode", "mode_1", "mode_2"} <= set(entities()), "initial entities missing")

        edited = {**device, "id": device_id}
        edited["commands"] = {"mode": {"type": "options", "values": {"1": "c1", "3": "c3"}}}
        synced = whispeer_test_harness("whispeer/sync_devices", devices={device_id: edited})
        assert device_id in synced["changed_ids"], synced

        current = entities()
        assert "mode_3" in current and "mode_2" not in current, current
        assert state(current["mode"]).get("attributes", {}).get("options") == ["1", "3"]

        whispeer_test_harness(
            "call_service",
            domain="button",
            service="press",
            service_data={"entity_id": current["mode_3"]},
        )
        wait_for(lambda: state(current["mode"]).get("state") == "3", "select did not follow the button")
    finally:
        whispeer_test_harness("whispeer/remove_device", device_id=device_id)
