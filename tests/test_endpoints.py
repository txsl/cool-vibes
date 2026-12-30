"""Endpoint tests via FastAPI TestClient with a stub controller (no BLE).

The stub's refresh() returns a disconnected snapshot so the background poller
launched at startup is a harmless no-op during tests; /api/status is asserted
against the separately-set cache (controller.latest).
"""
import time
import pytest
from fastapi.testclient import TestClient
import daikin_server as d

CANNED = {"connected": True, "power_on": True, "mode_id": 3, "mode": "Cool",
          "setpoint": 22.0, "cooling_setpoint": 22.0, "heating_setpoint": 22.0,
          "min_setpoint": 16.0, "max_setpoint": 32.0, "room_temp": 22,
          "outdoor_temp": None, "fan_id": 3, "fan": "Medium", "filter_dirty": False}


class StubController:
    def __init__(self):
        self.latest = dict(CANNED)
        self.device_info = {"model": "X"}   # non-empty so the poller skips the read
        self.filter_dirty = False
        self.calls = []

    async def refresh(self):
        return {"connected": False}         # keeps the poller from logging/reading

    async def read_device_info(self):
        return self.device_info

    async def read_filter(self):
        return self.filter_dirty

    async def set_power(self, on):
        self.calls.append(("power", on))

    async def set_mode(self, m):
        self.calls.append(("mode", m))

    async def set_setpoint(self, t):
        self.calls.append(("setpoint", t))

    async def set_fan(self, s):
        self.calls.append(("fan", s))

    async def disconnect(self):
        pass


@pytest.fixture
def client(tmp_path):
    store = d.HistoryStore(str(tmp_path / "h.db"))
    ctrl = StubController()
    app = d.build_app(ctrl, store)
    with TestClient(app) as c:
        c.ctrl = ctrl
        c.store = store
        yield c


def test_status_serves_cache(client):
    r = client.get("/api/status")
    assert r.status_code == 200
    status = r.json()
    assert status.pop("holds")["ceiling"] == 20
    assert status.pop("start_target") == 22
    assert status == CANNED


def test_history_shape_and_active_setpoint(client):
    now = int(time.time())
    client.store.insert_sample(now - 10, {"power_on": True, "mode_id": 3, "cooling_setpoint": 24.0,
        "heating_setpoint": 20.0, "room_temp": 23, "outdoor_temp": None, "fan_id": 3, "filter_dirty": False})
    client.store.insert_sample(now - 5, {"power_on": False, "mode_id": 4, "cooling_setpoint": 24.0,
        "heating_setpoint": 27.0, "room_temp": 22, "outdoor_temp": None, "fan_id": 1, "filter_dirty": True})
    j = client.get("/api/history?hours=1").json()
    assert j["t"] == [now - 10, now - 5]
    assert j["sp"] == [24.0, 27.0]          # Cool row -> cooling, Heat row -> heating
    assert j["room"] == [23, 22]
    assert j["power"] == [1, 0]
    assert j["mode"] == [3, 4]
    assert j["fan"] == [3, 1]
    assert j["filter"] == [0, 1]


def test_setpoint_in_range_calls_controller(client):
    r = client.post("/api/setpoint", json={"temp": 23})
    assert r.status_code == 200
    assert ("setpoint", 23) in client.ctrl.calls


def test_setpoint_out_of_range_rejected(client):
    r = client.post("/api/setpoint", json={"temp": 99})
    assert r.status_code == 400
    assert all(c[0] != "setpoint" for c in client.ctrl.calls)   # never reached the controller


def test_fan_validation(client):
    assert client.post("/api/fan", json={"speed": 6}).status_code == 400
    assert client.post("/api/fan", json={"speed": 3}).status_code == 200
    assert ("fan", 3) in client.ctrl.calls


def test_mode_validation(client):
    assert client.post("/api/mode", json={"mode": 99}).status_code == 400
    assert client.post("/api/mode", json={"mode": 3}).status_code == 200


def test_shared_holds(client, monkeypatch):
    from holds import LONDON
    from datetime import datetime
    now = datetime(2026, 12, 29, 11, tzinfo=LONDON).timestamp()
    monkeypatch.setattr(d.time, "time", lambda: now)
    assert client.post("/api/power", json={"on": False, "hold": True}).json()["holds"]["power"] is False
    assert client.post("/api/power", json={"on": True}).status_code == 409
    assert client.post("/api/setpoint", json={"temp": 15, "hold": True}).status_code == 400
    client.post("/api/setpoint", json={"temp": 21, "hold": True}).raise_for_status()
    h = client.get("/api/status").json()["holds"]
    assert h["power"] is False and h["temp"] == 21
    h = client.post("/api/cancel", json={"key": "power"}).json()["holds"]
    assert h["power"] is None and h["temp"] == 21
    assert client.ctrl.calls == [("power", False), ("setpoint", 21)]
    assert client.post("/api/cooling", json={"floor": 12}).status_code == 400
    assert client.post("/api/cooling", json={"floor": 24}).json()["holds"]["floor"] == 24
    assert client.post("/api/cooling", json={"floor": None}).json()["holds"]["floor"] is None
    assert client.post("/api/heating", json={"ceiling": 99}).status_code == 400
    assert client.post("/api/heating", json={"ceiling": None}).json()["holds"]["ceiling"] is None
    assert client.post("/api/prevention", json={"enabled": True}).json()["holds"]["prevent"] is True
    assert client.post("/api/prevention", json={"enabled": False}).json()["holds"]["prevent"] is False


def test_storage_failure_does_not_issue_unmanaged_commands(client):
    client.post("/api/prevention", json={"enabled": False}).raise_for_status()
    client.store.db.execute("PRAGMA query_only = ON")
    for path, body in [("power", {"on": True}), ("setpoint", {"temp": 20})]:
        response = client.post("/api/" + path, json={**body, "hold": True})
        assert response.status_code == 503
    assert not client.ctrl.calls


def test_cancel_during_initial_setpoint_write(client):
    client.ctrl.latest.update(mode_id=4, power_on=False, setpoint=23)
    async def cancel_during_write(temp):
        client.app.state.holds.save(power=None, shutdown=True)
    client.ctrl.set_setpoint = cancel_during_write
    result = client.post("/api/power", json={"on": True, "hold": True})
    assert result.json()["holds"]["shutdown"]
    assert ("power", True) not in client.ctrl.calls


def test_cancel_during_bluetooth_discovery_sends_no_power_packet(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock

    controller = d.Controller("test")
    store = d.HistoryStore(str(tmp_path / "test.db"))
    try:
        now = 1798542000
        holds = d.build_app(controller, store, clock=lambda: now).state.holds
        holds.manual(now, "power", True)
        assert controller.allow_start()

        async def connect():
            holds.save(power=None, shutdown=True)
            controller.client = AsyncMock()

        controller.ensure_connected = connect
        asyncio.run(controller.set_power(True))
        controller.client.write_gatt_char.assert_not_awaited()
    finally:
        store.close()


def test_history_london_afternoon(client):
    # 13:00 London is 12:00 UTC in July.
    from datetime import datetime, timezone
    first = int(datetime(2026, 7, 1, 12, tzinfo=timezone.utc).timestamp())
    end = first + 5 * 3600
    for ts in (first-1, first, end-1, end):
        client.store.insert_sample(ts, CANNED)
    data = client.get("/api/history?start=2026-07-01T13:00&end=2026-07-01T18:00").json()
    assert (data["start"], data["end"]) == (first, end)
    assert data["t"] == [first, end-1]


@pytest.mark.parametrize("day,hours", [("2026-03-29", 23), ("2026-10-25", 25)])
def test_history_whole_day(client, day, hours):
    data = client.get("/api/history", params={"start": day, "end": day}).json()
    assert data["end"] - data["start"] == hours * 3600
    assert data["t"] == []


@pytest.mark.parametrize("query", [
    "start=2026-07-01", "start=2026-07-01&end=2026-06-30",
    "start=2026-03-29T01:30&end=2026-03-29",
    "start=2026-01-01&end=2026-02-01", "start=invalid&end=2026-01-01",
    "start=2026-01-01&end=2026-02-01T00:01",
])
def test_invalid_history_range(client, query):
    assert client.get("/api/history?" + query).status_code == 400


def test_history_compressed_without_losing_readings(client):
    now = int(time.time())
    times = list(range(now - 86400, now, 60))
    client.store.db.executemany("INSERT INTO samples(ts,room_temp) VALUES (?,21)", [(t,) for t in times])
    response = client.get("/api/history?hours=168", headers={"Accept-Encoding": "gzip"})
    assert response.headers["content-encoding"] == "gzip"
    assert response.json()["t"] == times
