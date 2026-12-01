from __future__ import annotations

import asyncio

import pytest
from homeassistant.components.light import ColorMode

from whispeer.light import WhispeerDomainLight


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


def _build_domain_light_device() -> dict[str, object]:
    return {
        "id": "bench_light",
        "name": "Bench Light",
        "type": "ir",
        "domain": "light",
        "emitter": {"entity_id": "remote.rm4_test_bench"},
        "config": {
            "brightness": [25, 50, 100],
            "colorTemperature": [2700, 4000, 6500],
        },
        "commands": {
            "on": "light_on",
            "off": "light_off",
            "brighten": "light_brighten",
            "dim": "light_dim",
            "colder": "light_colder",
            "warmer": "light_warmer",
        },
    }


@pytest.mark.backend
@pytest.mark.whispeer_title(
    "Exposes standard light brightness and color-temperature control for managed domain lights that only have step commands."
)
def test_domain_light_supports_brightness_and_color_temperature() -> None:
    api = DummyApiClient()
    entity = WhispeerDomainLight(_build_domain_light_device(), api)
    entity.async_write_ha_state = lambda: None
    entity.hass = type("DummyHass", (), {"bus": type("DummyBus", (), {"async_fire": staticmethod(lambda *args, **kwargs: None)})()})()

    assert entity.supported_color_modes == {ColorMode.COLOR_TEMP}
    assert entity.color_mode == ColorMode.COLOR_TEMP

    entity._attr_is_on = True
    entity._attr_brightness = round(25 / 100 * 255)
    entity._attr_color_temp_kelvin = 2700

    asyncio.run(entity.async_turn_on(brightness=255, color_temp_kelvin=6500))

    assert [command["command_code"] for command in api.sent_commands] == [
        "light_on",
        "light_brighten",
        "light_brighten",
        "light_colder",
        "light_colder",
    ]
    assert entity.brightness == 255
    assert entity.color_temp_kelvin == 6500


@pytest.mark.backend
@pytest.mark.whispeer_title(
    "Accepts relative brightness-step requests through light.turn_on and maps them to the learned dim code."
)
def test_domain_light_supports_brightness_step_pct() -> None:
    api = DummyApiClient()
    entity = WhispeerDomainLight(_build_domain_light_device(), api)
    entity.async_write_ha_state = lambda: None
    entity.hass = type("DummyHass", (), {"bus": type("DummyBus", (), {"async_fire": staticmethod(lambda *args, **kwargs: None)})()})()

    entity._attr_is_on = True
    entity._attr_brightness = 255

    asyncio.run(entity.async_turn_on(brightness_step_pct=-80))

    assert [command["command_code"] for command in api.sent_commands] == [
        "light_on",
        "light_dim",
        "light_dim",
    ]
    assert entity.brightness == round(25 / 100 * 255)
