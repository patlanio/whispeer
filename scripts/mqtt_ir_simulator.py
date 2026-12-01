"""Replay cached Zigbee2MQTT IR emitters on a local test broker.

Runs inside the Home Assistant image (it already ships paho-mqtt). It loads a
cache written by ``scripts/mqtt_dev.py capture`` and:

  * publishes the cached Home Assistant discovery (retained) plus
    ``<base>/bridge/state`` so Home Assistant creates the same entities as for
    the real devices;
  * answers ``{"learn_ir_code": "ON"}`` with a state message carrying a new,
    deterministic ``learned_ir_code``;
  * records every ``ir_code_to_send`` as a retained
    ``whispeer-sim/<name>/last_sent`` message so tests can assert on it.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import threading
import time

import paho.mqtt.client as mqtt

SIM_PREFIX = "whispeer-sim"


def synthetic_code(name: str, index: int) -> str:
    digest = hashlib.sha256(f"{name}:{index}".encode()).digest()
    return base64.b64encode(digest * 2).decode()


class Simulator:
    def __init__(self, cache: dict, learn_delay: float) -> None:
        self.base = cache.get("base_topic") or "zigbee2mqtt"
        self.devices = {d["friendly_name"]: d for d in cache.get("devices") or []}
        self.learn_delay = learn_delay
        self.counters = {name: 0 for name in self.devices}
        self.states = {name: dict(d.get("state") or {}) for name, d in self.devices.items()}
        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2, client_id="whispeer-ir-simulator"
        )
        self.client.on_connect = self._on_connect
        self.client.on_message = self._on_message

    def _publish_state(self, name: str) -> None:
        self.client.publish(f"{self.base}/{name}", json.dumps(self.states[name]))

    def _on_connect(self, client, userdata, flags, reason_code, properties=None) -> None:
        client.publish(
            f"{self.base}/bridge/state", json.dumps({"state": "online"}), retain=True
        )
        for name, device in self.devices.items():
            for topic, payload in (device.get("discovery") or {}).items():
                client.publish(topic, payload, retain=True)
            client.publish(f"{self.base}/{name}/availability", json.dumps({"state": "online"}), retain=True)
            self._publish_state(name)
        client.subscribe(f"{self.base}/+/set")
        client.subscribe(f"{self.base}/+/set/+")
        print(f"simulator: serving {len(self.devices)} IR emitter(s)", flush=True)

    def _on_message(self, client, userdata, msg) -> None:
        parts = msg.topic[len(self.base) + 1:].split("/")
        name = parts[0]
        if name not in self.devices:
            return
        raw = msg.payload.decode("utf-8", errors="ignore")
        if len(parts) == 3:
            payload = {parts[2]: raw}
        else:
            try:
                payload = json.loads(raw)
            except ValueError:
                return
        if not isinstance(payload, dict):
            return
        if str(payload.get("learn_ir_code", "")).upper() == "ON":
            threading.Timer(self.learn_delay, self._learn, args=(name,)).start()
        code = payload.get("ir_code_to_send")
        if code:
            client.publish(f"{SIM_PREFIX}/{name}/last_sent", code, retain=True)
            print(f"simulator: {name} sent code ({len(code)} chars)", flush=True)

    def _learn(self, name: str) -> None:
        self.counters[name] += 1
        code = synthetic_code(name, self.counters[name])
        self.states[name]["learned_ir_code"] = code
        # Real emitters stamp each learn result; periodic reports carry "".
        self.states[name]["learned_ir_timings"] = {
            "modulation": 38000,
            "timestamp": int(time.time() * 1000),
            "timings": [],
        }
        self._publish_state(name)
        self.client.publish(f"{SIM_PREFIX}/{name}/last_learned", code, retain=True)
        print(f"simulator: {name} learned code #{self.counters[name]}", flush=True)

    def run(self, host: str, port: int) -> None:
        while True:
            try:
                self.client.connect(host, port)
                break
            except OSError:
                time.sleep(1)
        self.client.loop_forever()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="localhost")
    parser.add_argument("--port", default=1883, type=int)
    parser.add_argument("--cache", required=True)
    parser.add_argument("--learn-delay", default=1.0, type=float)
    args = parser.parse_args()
    with open(args.cache, encoding="utf-8") as handle:
        cache = json.load(handle)
    Simulator(cache, args.learn_delay).run(args.host, args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
