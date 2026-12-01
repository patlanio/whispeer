from __future__ import annotations

import asyncio

import pytest
from homeassistant.components.fan import FanEntityFeature

from whispeer.fan import WhispeerFan


class DummyApiClient:
    def __init__(self) -> None:
        self.sent_commands: list[dict[str, str]] = []

    async def async_send_command(
        self,
        *,
        device_id: str,
        device_type: str,
        command_name: str,
        command_code: str,
        emitter_data: dict | None = None,
    ) -> dict[str, str]:
        self.sent_commands.append(
            {
                "device_id": device_id,
                "device_type": device_type,
                "command_name": command_name,
                "command_code": command_code,
            }
        )
        return {"status": "success"}


def _build_direct_fan_device() -> dict[str, object]:
    return {
        "id": "office_fan",
        "name": "Office fan",
        "type": "ir",
        "domain": "fan",
        "emitter": {"entity_id": "remote.rm4_test_bench"},
        "config": {"fan_model": "direct", "speeds": ["low", "medium", "high"]},
        "commands": {
            "off": "off_code",
            "speeds": {
                "low": "low_code",
                "medium": "medium_code",
                "high": "high_code",
            },
        },
    }


@pytest.mark.backend
@pytest.mark.whispeer_title(
    "Exposes set_percentage for direct fans and maps percentage requests to the matching learned preset."
)
def test_direct_fan_supports_set_percentage() -> None:
    api = DummyApiClient()
    entity = WhispeerFan(_build_direct_fan_device(), api)
    entity.async_write_ha_state = lambda: None
    entity._fire_state_update = lambda: None

    assert entity.supported_features & FanEntityFeature.SET_SPEED
    assert entity.supported_features & FanEntityFeature.PRESET_MODE

    asyncio.run(entity.async_set_percentage(67))

    assert api.sent_commands[-1]["command_code"] == "high_code"
    assert entity.preset_mode == "high"
    assert entity.percentage == 100


@pytest.mark.backend
@pytest.mark.whispeer_title(
    "Turns direct-model fans off when set_percentage receives zero."
)
def test_direct_fan_zero_percentage_turns_off() -> None:
    api = DummyApiClient()
    entity = WhispeerFan(_build_direct_fan_device(), api)
    entity.async_write_ha_state = lambda: None
    entity._fire_state_update = lambda: None

    asyncio.run(entity.async_set_preset_mode("medium"))
    asyncio.run(entity.async_set_percentage(0))

    assert api.sent_commands[-1]["command_code"] == "off_code"
    assert entity.is_on is False
    assert entity.percentage == 0
