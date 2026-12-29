"""Exercise the isolated demo through its real HTTP routes and poller."""
import asyncio

import pytest

from fastapi.testclient import TestClient

import preview


@pytest.fixture
def simulation(monkeypatch):
    # Advance the poller explicitly instead of waiting on wall time.
    ticks = asyncio.Queue()

    async def next_tick(_):
        ticks.task_done()
        await ticks.get()

    class ControlledAsyncio:
        sleep = staticmethod(next_tick)

        def __getattr__(self, name):
            return getattr(asyncio, name)

    monkeypatch.setattr(preview.server, "asyncio", ControlledAsyncio())
    ticks.put_nowait(None)
    ticks.get_nowait()
    with TestClient(preview.demo()) as client:
        async def tick():
            await ticks.join()
            await ticks.put(None)
            await ticks.join()

        def expect(shutdown=None, **fields):
            client.portal.call(tick)
            client.portal.call(tick)
            current = client.get("/api/status").json()
            if shutdown is not None:
                assert current["holds"]["shutdown"] == shutdown
            for key, value in fields.items():
                assert current[key] == value
            return current

        yield client, expect


def test_local_preview(simulation):
    client, expect = simulation
    def post(path, **body):
        result = client.post(path, json=body)
        result.raise_for_status()
        return result.json()

    assert "Local simulation" in client.get("/").text
    timestamps = client.get("/api/history").json()["t"]
    assert len(timestamps) > 1 and max(b-a for a,b in zip(timestamps,timestamps[1:])) < 600
    post("/api/power", on=False, hold=True)
    post("/demo/reset")
    expect(power_on=False)
    post("/api/power", on=True, hold=True)
    post("/demo/off")
    expect(power_on=True)
    post("/api/setpoint", temp=21, hold=True)
    post("/demo/reset")
    expect(setpoint=21)
    post("/demo/connection")
    post("/demo/close")
    assert expect(connected=False)["holds"]["shutdown"]
    post("/demo/connection")
    expect(power_on=False)
    post("/demo/morning")
    expect(power_on=False)
    post("/api/power", on=True, hold=True)
    expect(power_on=True, setpoint=20)
    post("/demo/reset")
    expect(power_on=True, setpoint=20)
    post("/demo/later")
    post("/demo/close")
    expect(power_on=False, shutdown=False)
    post("/demo/reset")
    expect(power_on=False)
    post("/api/prevention", enabled=False)
    post("/demo/morning")
    expect(power_on=True, setpoint=20)


def test_preview_jump_to_custom_switch_off(simulation):
    client, expect = simulation
    assert client.post("/api/timer", json={"minutes": 15}).status_code == 400
    client.post("/api/power", json={"on": True, "hold": True}).raise_for_status()
    assert client.post("/api/timer", json={"at": "00:30"}).status_code == 400
    client.post("/api/timer", json={"minutes": 30}).raise_for_status()
    client.post("/api/timer", json={"at": "19:00"}).raise_for_status()
    assert client.post("/demo/close").json()["time"].endswith("19:00")
    expect(power_on=False)

def test_stale_release_cannot_cancel_an_on_timer(simulation):
    client, expect = simulation
    client.post("/api/prevention", json={"enabled": False}).raise_for_status()
    client.post("/api/power", json={"on": False, "hold": True}).raise_for_status()
    client.post("/api/power", json={"on": True, "hold": True}).raise_for_status()
    assert client.post("/api/cancel", json={"key": "power"}).status_code == 409
    client.post("/demo/close").raise_for_status()
    expect(power_on=False)


def test_withdraw_pending_start_while_disconnected(simulation):
    client, expect = simulation
    client.post("/api/prevention", json={"enabled": False}).raise_for_status()
    client.post("/api/power", json={"on": True, "hold": True}).raise_for_status()
    assert client.post("/api/stop-pending").status_code == 409
    client.post("/demo/connection").raise_for_status()
    result = client.post("/api/stop-pending")
    assert result.json()["holds"]["shutdown"]
    client.post("/demo/close").raise_for_status()
    client.post("/demo/connection").raise_for_status()
    expect(power_on=False)
