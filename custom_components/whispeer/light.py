"""Light platform for Whispeer."""
from __future__ import annotations

import logging
from math import isclose
from typing import Any

from homeassistant.components.light import ColorMode, LightEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CMD_TYPE_LIGHT,
    DEVICE_DOMAIN_LIGHT,
    DOMAIN,
    SIGNAL_WHISPEER_DATA_UPDATED,
    SIGNAL_WHISPEER_NEW_DEVICE,
)
from .entity import WhispeerBaseEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Whispeer light entities from a config entry."""
    coordinator = hass.data[DOMAIN][entry.entry_id]
    api = coordinator.api

    registered: set[str] = set()

    def _entities_from_device(device: dict[str, Any]) -> list[WhispeerLight]:
        result: list[WhispeerLight] = []
        if device.get("domain") == DEVICE_DOMAIN_LIGHT:
            uid = f"whispeer_{device['id']}_domain_light"
            if uid not in registered:
                result.append(WhispeerDomainLight(device, api))
                registered.add(uid)
        for cmd_name, cmd_cfg in (device.get("commands") or {}).items():
            if not isinstance(cmd_cfg, dict):
                continue
            if cmd_cfg.get("type") == CMD_TYPE_LIGHT:
                uid = f"whispeer_{device['id']}_{cmd_name}"
                if uid not in registered:
                    result.append(WhispeerLight(device, cmd_name, cmd_cfg, api))
                    registered.add(uid)
        return result

    devices = await api.async_get_devices()
    entities: list[WhispeerLight] = []
    for device in devices:
        entities.extend(_entities_from_device(device))
    if entities:
        async_add_entities(entities)

    @callback
    def _on_new_device(device_data: dict[str, Any]) -> None:
        new = _entities_from_device(device_data)
        if new:
            async_add_entities(new)

    @callback
    def _on_data_updated(current_device_ids: set[str]) -> None:
        hass.async_create_task(_async_refresh(current_device_ids))

    async def _async_refresh(known_ids: set[str]) -> None:
        all_devices = await api.async_get_devices()
        new: list[WhispeerLight] = []
        for device in all_devices:
            if device["id"] in known_ids:
                new.extend(_entities_from_device(device))
        if new:
            async_add_entities(new)

    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_WHISPEER_NEW_DEVICE, _on_new_device)
    )
    entry.async_on_unload(
        async_dispatcher_connect(hass, SIGNAL_WHISPEER_DATA_UPDATED, _on_data_updated)
    )


class WhispeerLight(WhispeerBaseEntity, LightEntity):
    """Representation of a Whispeer IR/RF light (on/off only)."""

    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_color_modes = {ColorMode.ONOFF}

    def __init__(
        self,
        device_data: dict[str, Any],
        command_name: str,
        command_cfg: dict[str, Any],
        api_client: Any,
    ) -> None:
        super().__init__(device_data, command_name, command_cfg, api_client)
        self._attr_is_on = False

    async def async_added_to_hass(self) -> None:
        """Restore last state from the recorder on startup."""
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None:
            self._attr_is_on = last.state == "on"
            self.async_write_ha_state()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Send the ON code and update state optimistically."""
        code = self._command_cfg.get("values", {}).get("on", "")
        if code:
            await self._async_send_code(code)
        self._attr_is_on = True
        self.async_write_ha_state()
        self.hass.bus.async_fire("whispeer_state_update", {
            "entity_id": self.entity_id,
            "device_id": self._device_data["id"],
            "command_name": self._command_name,
            "state": "on",
        })

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Send the OFF code and update state optimistically."""
        code = self._command_cfg.get("values", {}).get("off", "")
        if code:
            await self._async_send_code(code)
        self._attr_is_on = False
        self.async_write_ha_state()
        self.hass.bus.async_fire("whispeer_state_update", {
            "entity_id": self.entity_id,
            "device_id": self._device_data["id"],
            "command_name": self._command_name,
            "state": "off",
        })


class WhispeerDomainLight(WhispeerBaseEntity, LightEntity):
    """Device-level IR light with incremental brightness/color-temp controls."""

    def __init__(self, device_data: dict[str, Any], api_client: Any) -> None:
        super().__init__(device_data, "domain_light", {}, api_client)
        self._attr_has_entity_name = False
        self._attr_name = device_data.get("name", device_data.get("id", "light"))
        self._commands = device_data.get("commands") or {}
        self._config = device_data.get("config") or {}
        self._attr_is_on = False
        self._brightness_levels = _normalize_levels(
            self._config.get("brightness"),
            fallback=[25, 50, 100] if "brighten" in self._commands or "dim" in self._commands else None,
        )
        self._color_temperature_levels = _normalize_levels(
            self._config.get("colorTemperature"),
            fallback=[2700, 4000, 6500] if "warmer" in self._commands or "colder" in self._commands else None,
        )

        if self._color_temperature_levels:
            self._attr_color_mode = ColorMode.COLOR_TEMP
            self._attr_supported_color_modes = {ColorMode.COLOR_TEMP}
            self._attr_min_color_temp_kelvin = min(self._color_temperature_levels)
            self._attr_max_color_temp_kelvin = max(self._color_temperature_levels)
            self._attr_color_temp_kelvin = self._color_temperature_levels[len(self._color_temperature_levels) // 2]
        elif self._brightness_levels:
            self._attr_color_mode = ColorMode.BRIGHTNESS
            self._attr_supported_color_modes = {ColorMode.BRIGHTNESS}
            self._attr_color_temp_kelvin = None
        else:
            self._attr_color_mode = ColorMode.ONOFF
            self._attr_supported_color_modes = {ColorMode.ONOFF}
            self._attr_color_temp_kelvin = None

        self._attr_brightness = (
            _percent_to_ha_brightness(self._brightness_levels[-1])
            if self._brightness_levels
            else None
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last = await self.async_get_last_state()
        if last is not None:
            self._attr_is_on = last.state == "on"
            brightness = last.attributes.get("brightness")
            if isinstance(brightness, (int, float)):
                self._attr_brightness = int(brightness)
            color_temp_kelvin = last.attributes.get("color_temp_kelvin")
            if isinstance(color_temp_kelvin, (int, float)):
                self._attr_color_temp_kelvin = int(color_temp_kelvin)
            elif self._color_temperature_levels:
                legacy_color_temp = last.attributes.get("color_temp")
                if isinstance(legacy_color_temp, (int, float)) and legacy_color_temp > 0:
                    self._attr_color_temp_kelvin = round(1000000 / legacy_color_temp)

    async def async_turn_on(self, **kwargs: Any) -> None:
        code = self._commands.get("on", "")
        if code:
            await self._async_send_code(code)
        self._attr_is_on = True

        brightness_target = _resolve_light_brightness_target(kwargs, self._attr_brightness)
        if brightness_target is not None and self._brightness_levels:
            await self._async_move_brightness(brightness_target)
        elif self._brightness_levels and self._attr_brightness is None:
            self._attr_brightness = _percent_to_ha_brightness(self._brightness_levels[-1])

        color_temp_target = _resolve_color_temp_kelvin(kwargs, self._attr_color_temp_kelvin)
        if color_temp_target is not None and self._color_temperature_levels:
            await self._async_move_color_temperature(color_temp_target)

        self.async_write_ha_state()
        self.hass.bus.async_fire("whispeer_state_update", {
            "entity_id": self.entity_id,
            "device_id": self._device_data["id"],
            "command_name": "domain_light",
            "type": "light",
            "state": "on",
            "attributes": {
                "brightness": self._attr_brightness,
                "color_temp_kelvin": self._attr_color_temp_kelvin,
            },
        })

    async def async_turn_off(self, **kwargs: Any) -> None:
        code = self._commands.get("off", "")
        if code:
            await self._async_send_code(code)
        self._attr_is_on = False
        self.async_write_ha_state()
        self.hass.bus.async_fire("whispeer_state_update", {
            "entity_id": self.entity_id,
            "device_id": self._device_data["id"],
            "command_name": "domain_light",
            "type": "light",
            "state": "off",
            "attributes": {
                "brightness": self._attr_brightness,
                "color_temp_kelvin": self._attr_color_temp_kelvin,
            },
        })

    async def _async_move_brightness(self, target_brightness: int) -> None:
        current_index = _closest_index(
            self._brightness_levels,
            _ha_brightness_to_percent(self._attr_brightness),
        )
        target_index = _closest_index(
            self._brightness_levels,
            _ha_brightness_to_percent(target_brightness),
        )
        if current_index is None or target_index is None:
            self._attr_brightness = target_brightness
            return
        await self._async_move_index(
            current_index=current_index,
            target_index=target_index,
            increase_command="brighten",
            decrease_command="dim",
        )
        self._attr_brightness = _percent_to_ha_brightness(self._brightness_levels[target_index])

    async def _async_move_color_temperature(self, target_kelvin: int) -> None:
        current_index = _closest_index(
            self._color_temperature_levels,
            self._attr_color_temp_kelvin,
        )
        target_index = _closest_index(self._color_temperature_levels, target_kelvin)
        if current_index is None or target_index is None:
            self._attr_color_temp_kelvin = target_kelvin
            return
        await self._async_move_index(
            current_index=current_index,
            target_index=target_index,
            increase_command="colder",
            decrease_command="warmer",
        )
        self._attr_color_temp_kelvin = self._color_temperature_levels[target_index]

    async def _async_move_index(
        self,
        *,
        current_index: int,
        target_index: int,
        increase_command: str,
        decrease_command: str,
    ) -> None:
        if current_index == target_index:
            return

        step = 1 if target_index > current_index else -1
        command_name = increase_command if step > 0 else decrease_command
        code = self._commands.get(command_name, "")
        if not code:
            _LOGGER.warning("No IR code learned for command '%s'", command_name)
            return

        for _ in range(current_index, target_index, step):
            await self._async_send_code(code)


def _normalize_levels(raw_values: Any, fallback: list[int] | None = None) -> list[int]:
    values = raw_values if isinstance(raw_values, list) else fallback or []
    parsed: list[int] = []
    for value in values:
        try:
            parsed_value = int(value)
        except (TypeError, ValueError):
            continue
        if parsed_value not in parsed:
            parsed.append(parsed_value)
    return sorted(parsed)


def _percent_to_ha_brightness(percent: int) -> int:
    return max(1, min(255, round(percent / 100 * 255)))


def _ha_brightness_to_percent(brightness: int | None) -> int | None:
    if brightness is None:
        return None
    return max(0, min(100, round(brightness / 255 * 100)))


def _closest_index(levels: list[int], target: int | None) -> int | None:
    if not levels or target is None:
        return None
    return min(range(len(levels)), key=lambda idx: abs(levels[idx] - target))


def _resolve_light_brightness_target(
    kwargs: dict[str, Any],
    current_brightness: int | None,
) -> int | None:
    brightness = kwargs.get("brightness")
    if isinstance(brightness, (int, float)):
        return int(brightness)

    brightness_pct = kwargs.get("brightness_pct")
    if isinstance(brightness_pct, (int, float)):
        return _percent_to_ha_brightness(int(brightness_pct))

    base_brightness = current_brightness or 255

    brightness_step = kwargs.get("brightness_step")
    if isinstance(brightness_step, (int, float)):
        return max(1, min(255, round(base_brightness + brightness_step)))

    brightness_step_pct = kwargs.get("brightness_step_pct")
    if isinstance(brightness_step_pct, (int, float)):
        step = round(float(brightness_step_pct) / 100 * 255)
        return max(1, min(255, base_brightness + step))

    return None


def _resolve_color_temp_kelvin(
    kwargs: dict[str, Any],
    current_kelvin: int | None,
) -> int | None:
    color_temp_kelvin = kwargs.get("color_temp_kelvin")
    if isinstance(color_temp_kelvin, (int, float)):
        return int(color_temp_kelvin)

    color_temp = kwargs.get("color_temp")
    if isinstance(color_temp, (int, float)) and not isclose(float(color_temp), 0.0):
        return round(1000000 / float(color_temp))

    return current_kelvin if kwargs.get("color_temp") is not None else None

