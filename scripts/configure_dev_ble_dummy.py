from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
CUSTOM_COMPONENTS_ROOT = REPO_ROOT / "custom_components"

for entry in (str(REPO_ROOT), str(CUSTOM_COMPONENTS_ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)


from whispeer.tests.browser_support import (  # noqa: E402
    _call_ha_ws_command_async,
    _issue_frontend_tokens,
    _run_async_in_thread,
)
from whispeer.tests.runtime import build_test_settings  # noqa: E402


DUMMY_BLE_INTERFACE = {
    "label": "hci-dev - 00:00:00:00:00:00 (dummy)",
    "hci_name": "hci-dev",
    "mac": "00:00:00:00:00:00",
    "status": "UP",
    "can_emit": True,
    "source": "dev_dummy",
}


def _build_settings(args: argparse.Namespace):
    return build_test_settings(
        options={
            "whispeer_base_url": args.base_url,
            "whispeer_ws_url": args.ws_url,
            "whispeer_container_name": args.container_name,
            "whispeer_timeout_ms": args.timeout_ms,
        },
        env=os.environ,
    )


def _call_ws(settings, payload: dict[str, Any], *, command_id: int) -> dict[str, Any]:
    tokens = _issue_frontend_tokens(settings)
    response = _run_async_in_thread(
        _call_ha_ws_command_async(
            settings.ws_url,
            tokens["access_token"],
            {"id": command_id, **payload},
            settings.timeout_ms,
        )
    )
    return response


def _ensure_dummy_ble_interface(settings) -> int:
    interfaces_response = _call_ws(
        settings,
        {"type": "whispeer/get_interfaces", "device_type": "ble"},
        command_id=1,
    )
    if interfaces_response.get("success"):
        interfaces = interfaces_response.get("result", {}).get("interfaces") or []
        if interfaces:
            print(f"Detected {len(interfaces)} real BLE interface(s); skipping dummy configuration.")
            return 0

    configure_response = _call_ws(
        settings,
        {
            "type": "whispeer/test/configure",
            "config": {
                "interfaces": {"ble": [DUMMY_BLE_INTERFACE]},
                "replace_interfaces": True,
                "ble_scan": {DUMMY_BLE_INTERFACE["mac"]: {"devices": []}},
                "ble_emit": {
                    "enabled": True,
                    "success": True,
                    "message": "Development BLE dummy emit completed",
                    "match": {"adapter": DUMMY_BLE_INTERFACE["hci_name"]},
                },
            },
        },
        command_id=2,
    )
    if not configure_response.get("success"):
        error = configure_response.get("error") or {}
        raise SystemExit(
            f"Failed to configure development BLE dummy: {error.get('message') or configure_response}"
        )

    print("Configured development BLE dummy interface because no real BLE adapters were available.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Configure development-only Whispeer BLE overrides when no real BLE adapter is available."
    )
    parser.add_argument("--base-url", default=os.environ.get("WHISPEER_BASE_URL", "http://localhost:8125"))
    parser.add_argument("--ws-url", default=os.environ.get("WHISPEER_WS_URL", "ws://localhost:8125/api/websocket"))
    parser.add_argument("--container-name", default=os.environ.get("WHISPEER_CONTAINER_NAME", "hass-dev"))
    parser.add_argument("--timeout-ms", type=int, default=int(os.environ.get("WHISPEER_TIMEOUT_MS", "4000")))
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    settings = _build_settings(args)
    return _ensure_dummy_ble_interface(settings)


if __name__ == "__main__":
    raise SystemExit(main())
