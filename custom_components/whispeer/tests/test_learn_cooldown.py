from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from whispeer import api
from whispeer.learn_provider import LearnSession


def _fake_client():
    events: list[tuple[str, dict]] = []
    return SimpleNamespace(
        _record_test_event=lambda category, action, **details: events.append((action, details))
    ), events


async def _learn(started: list[float]) -> None:
    started.append(time.monotonic())


@pytest.mark.backend
@pytest.mark.whispeer_title(
    "Waits out the hub's confirmation blink before starting the next learn on the same hub."
)
def test_next_learn_waits_for_cooldown(monkeypatch) -> None:
    monkeypatch.setattr(api, "LEARN_COOLDOWN_SECONDS", 0.3)
    monkeypatch.setattr(api, "_LAST_LEARN_END", {})
    client, events = _fake_client()
    started: list[float] = []

    async def scenario() -> None:
        run = api.WhispeerApiClient._run_learn_session
        await run(client, "remote.hub", LearnSession("a", "ir", "remote.hub"), _learn(started))
        await run(client, "remote.hub", LearnSession("b", "ir", "remote.hub"), _learn(started))
        await run(client, "remote.other", LearnSession("c", "ir", "remote.other"), _learn(started))

    asyncio.run(scenario())

    assert started[1] - started[0] >= 0.25
    assert started[2] - started[1] < 0.1
    assert [action for action, _ in events] == ["cooldown_wait"]


@pytest.mark.backend
@pytest.mark.whispeer_title("Records the hub's learn end even when the provider fails.")
def test_cooldown_recorded_after_failure(monkeypatch) -> None:
    monkeypatch.setattr(api, "_LAST_LEARN_END", {})
    client, _ = _fake_client()

    async def failing() -> None:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        asyncio.run(
            api.WhispeerApiClient._run_learn_session(
                client, "remote.hub", LearnSession("a", "ir", "remote.hub"), failing()
            )
        )
    assert "remote.hub" in api._LAST_LEARN_END
