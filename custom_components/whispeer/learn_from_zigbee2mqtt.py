"""Zigbee2MQTT IR emitter provider (learn + send over MQTT).

Zigbee IR blasters such as the Tuya/HOBEIAN ZG-IR01 or ZS06 do not expose a
``remote.*`` entity. Zigbee2MQTT exposes them through MQTT instead:

  learn: publish ``{"learn_ir_code": "ON"}`` to ``<base>/<name>/set`` and wait
         for a state message carrying a new ``learned_ir_code``
  send : publish ``{"ir_code_to_send": "<code>"}`` to ``<base>/<name>/set``

Emitters are discovered from the HA device registry (devices created by
Zigbee2MQTT discovery that have a ``learned_ir_code`` entity), so they show up
as interfaces next to the ``remote.*`` hubs.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Awaitable, Callable

from homeassistant.helpers import device_registry as dr, entity_registry as er

from .hass_client import iter_device_entries
from .learn_provider import LearnProvider, LearnSession
from .test_support import get_test_harness

_LOGGER = logging.getLogger(__package__)

SOURCE = "zigbee2mqtt"
DEFAULT_BASE_TOPIC = "zigbee2mqtt"
IDENTIFIER_PREFIX = "zigbee2mqtt_"
LEARNED_CODE_KEY = "learned_ir_code"
LEARN_TIMEOUT = 30
# Allowed clock skew between Zigbee2MQTT and Home Assistant hosts.
TIMESTAMP_SLACK_MS = 5000


def _identifier_ieee(device: Any) -> str | None:
    for domain, identifier in getattr(device, "identifiers", set()) or set():
        if domain == "mqtt" and str(identifier).startswith(IDENTIFIER_PREFIX):
            return str(identifier)[len(IDENTIFIER_PREFIX):]
    return None


def _learned_code_entity(entity_registry: Any, device_id: str) -> str | None:
    for entry in er.async_entries_for_device(entity_registry, device_id):
        if LEARNED_CODE_KEY in (entry.unique_id or ""):
            return entry.entity_id
    return None


def is_zigbee2mqtt_emitter(emitter: dict | None) -> bool:
    return bool(emitter) and emitter.get("source") == SOURCE


def discover_emitters(hass: Any, base_topic: str = DEFAULT_BASE_TOPIC) -> list[dict]:
    """Return Zigbee2MQTT IR emitters known to Home Assistant as interfaces."""
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)
    emitters: list[dict] = []
    for device in iter_device_entries(device_registry):
        ieee = _identifier_ieee(device)
        if not ieee:
            continue
        entity_id = _learned_code_entity(entity_registry, device.id)
        if not entity_id:
            continue
        name = device.name or ieee
        label_name = device.name_by_user or name
        emitters.append(
            {
                "label": f"{label_name} (Zigbee2MQTT)",
                "entity_id": entity_id,
                "model": device.model_id or device.model or "",
                "manufacturer": device.manufacturer or "",
                "capabilities": ["ir"],
                "source": SOURCE,
                "ieee": ieee,
                "mqtt_topic": f"{base_topic}/{name}",
            }
        )
    return emitters


def resolve_topic(
    hass: Any, emitter: dict | None = None, entity_id: str = "",
    base_topic: str = DEFAULT_BASE_TOPIC,
) -> str | None:
    """Resolve the device topic, preferring the live device registry name."""
    emitter = emitter or {}
    entity_id = entity_id or emitter.get("entity_id") or ""
    ieee = emitter.get("ieee") or ""
    for item in discover_emitters(hass, base_topic):
        if (ieee and item["ieee"] == ieee) or (entity_id and item["entity_id"] == entity_id):
            return item["mqtt_topic"]
    return emitter.get("mqtt_topic") or None


async def _default_publish(hass: Any, topic: str, payload: str) -> None:
    from homeassistant.components import mqtt

    await mqtt.async_publish(hass, topic, payload)


async def _default_subscribe(
    hass: Any, topic: str, callback: Callable[[Any], None]
) -> Callable[[], None]:
    from homeassistant.components import mqtt

    return await mqtt.async_subscribe(hass, topic, callback)


def _extract_learned_code(payload: Any) -> tuple[str | None, int | None]:
    """Return ``(learned_ir_code, learned_ir_timings.timestamp)`` from a state message."""
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8", errors="ignore")
    try:
        data = json.loads(payload)
    except (TypeError, ValueError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    code = data.get(LEARNED_CODE_KEY)
    timings = data.get("learned_ir_timings")
    timestamp = timings.get("timestamp") if isinstance(timings, dict) else None
    return (
        code if isinstance(code, str) and code else None,
        timestamp if isinstance(timestamp, (int, float)) else None,
    )


def is_new_learn_result(
    code: str | None, timestamp: int | None, *, baseline: str | None, started_ms: float
) -> bool:
    """Tell a fresh learn result apart from a repeated state report.

    Zigbee2MQTT repeats the last ``learned_ir_code`` in every state message
    (temperature, battery...). Emitters that report ``learned_ir_timings``
    stamp each learn result, so a stamp newer than the session start marks a
    new result even when the code is identical (same button learned twice).
    Without a stamp, only a code different from the previous one counts.
    """
    if not code:
        return False
    if timestamp is not None:
        return timestamp >= started_ms - TIMESTAMP_SLACK_MS
    return code != baseline


class Zigbee2MqttLearnProvider(LearnProvider):
    """Learn and send IR codes through a Zigbee2MQTT IR emitter."""

    NAME = SOURCE

    def __init__(
        self,
        hass: Any,
        *,
        publish: Callable[[Any, str, str], Awaitable[None]] | None = None,
        subscribe: Callable[[Any, str, Callable[[Any], None]], Awaitable[Callable[[], None]]] | None = None,
        timeout: float = LEARN_TIMEOUT,
    ) -> None:
        super().__init__(hass)
        self._publish = publish or _default_publish
        self._subscribe = subscribe or _default_subscribe
        self._timeout = timeout

    @classmethod
    def can_handle(cls, device_type: str, manufacturer: str) -> bool:
        return (device_type or "").lower() == "ir"

    def _record_test_event(self, action: str, **details: Any) -> None:
        get_test_harness(self._hass).record("zigbee2mqtt", action, **details)

    async def start(self, session: LearnSession, emitter: dict | None = None) -> None:
        """Ask the emitter to learn and wait for a new ``learned_ir_code``.

        See ``is_new_learn_result`` for how repeated state reports are ignored.
        """
        topic = resolve_topic(self._hass, emitter, session.hub_entity_id)
        if not topic:
            session.update_status(
                "error", error_message=f"No Zigbee2MQTT topic for {session.hub_entity_id}"
            )
            return

        state = self._hass.states.get(session.hub_entity_id)
        baseline = state.state if state is not None else None
        started_ms = time.time() * 1000
        loop = asyncio.get_running_loop()
        learned: asyncio.Future[str] = loop.create_future()

        def _on_message(msg: Any) -> None:
            if getattr(msg, "retain", False) or learned.done():
                return
            code, timestamp = _extract_learned_code(getattr(msg, "payload", None))
            if is_new_learn_result(
                code, timestamp, baseline=baseline, started_ms=started_ms
            ):
                learned.set_result(code)

        unsubscribe: Callable[[], None] | None = None
        try:
            unsubscribe = await self._subscribe(self._hass, topic, _on_message)
            session.update_status("learning")
            await self._publish(
                self._hass, f"{topic}/set", json.dumps({"learn_ir_code": "ON"})
            )
            self._record_test_event(
                "learn_requested", session_id=session.session_id, topic=topic
            )
            code = await asyncio.wait_for(learned, timeout=self._timeout)
            session.phase = "completed"
            session.update_status("completed", command_data=code)
            self._record_test_event(
                "learn_completed", session_id=session.session_id, code_length=len(code)
            )
        except asyncio.CancelledError:
            # Stopped from the panel: take the emitter out of learning mode.
            session.update_status("cancelled", error_message="Learning cancelled")
            try:
                await self._publish(
                    self._hass, f"{topic}/set", json.dumps({"learn_ir_code": "OFF"})
                )
            except Exception:  # noqa: BLE001 - best effort
                _LOGGER.debug("Could not stop learning on %s", topic)
            raise
        except asyncio.TimeoutError:
            session.update_status("timeout", error_message="No code received within timeout")
            self._record_test_event("learn_timeout", session_id=session.session_id)
        except Exception as exc:  # noqa: BLE001 - surface any MQTT failure to the UI
            _LOGGER.exception("Zigbee2MQTT learn failed on %s", topic)
            session.update_status("error", error_message=str(exc))
        finally:
            if unsubscribe:
                unsubscribe()

    async def send_command(self, emitter: dict, code: str) -> bool:
        """Publish ``ir_code_to_send`` for the emitter. Returns success."""
        topic = resolve_topic(self._hass, emitter)
        if not topic:
            _LOGGER.error("No Zigbee2MQTT topic for emitter %s", emitter)
            return False
        try:
            await self._publish(
                self._hass, f"{topic}/set", json.dumps({"ir_code_to_send": code})
            )
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Zigbee2MQTT send failed on %s", topic)
            return False
        self._record_test_event("send_published", topic=topic, code_length=len(code))
        return True
