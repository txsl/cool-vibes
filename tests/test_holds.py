import asyncio
import sqlite3
from datetime import datetime
from unittest.mock import AsyncMock

import pytest

from holds import Holds, LONDON


def at(hour, day=29, month=12):
    return datetime(2026, month, day, hour, tzinfo=LONDON).timestamp()


@pytest.fixture
def holds():
    db = sqlite3.connect(":memory:")
    yield Holds(db)
    db.close()


def poll(holds, now, **status):
    controller = AsyncMock()
    sample = dict(connected=True, power_on=True, mode_id=4, setpoint=23,
                  min_setpoint=16, max_setpoint=32)
    asyncio.run(holds.enforce(controller, {**sample, **status}, now))
    return [(name, args[0]) for name, args, _ in controller.mock_calls]


def test_off_corrects_restart_and_expires_without_powering_on(holds):
    holds.manual(at(8), "power", False)
    assert not poll(holds, at(8), power_on=False)
    assert poll(Holds(holds.db), at(10)) == [("set_power", False)]
    assert not poll(holds, at(18), power_on=False)
    assert poll(holds, at(19)) == [("set_power", False)]


@pytest.mark.parametrize("month", [6, 12])
def test_on_shutdown_even_after_disconnect_and_restart(holds, month):
    t = at(17, month=month)
    holds.manual(t, "power", True)
    assert poll(holds, t, power_on=False) == [("set_power", True)]
    assert not poll(holds, t+3600, connected=False)
    holds = Holds(holds.db)
    assert poll(holds, t+3610) == [("set_power", False)]
    assert not poll(holds, t+3620, power_on=False)
    assert poll(holds, t+3800) == [("set_power", False)]
    holds.manual(t+4000, "power", True)
    assert holds.state(t+4000)["power"] is True
    assert poll(holds, t+7600) == [("set_power", False)]


def test_temperature_without_forcing_power(holds):
    holds.save(prevent=False)
    holds.manual(at(7), "temp", 21)
    assert not poll(holds, at(7), power_on=False)
    assert not poll(holds, at(7), setpoint=21)
    assert not poll(holds, at(7), min_setpoint=22)
    assert not poll(holds, at(7), mode_id=0)
    assert poll(holds, at(7)) == [("set_setpoint", 21)]
    assert poll(holds, at(12)) == [("set_setpoint", 21)]
    assert poll(holds, at(18)) == [("set_setpoint", 20)]


def test_ceiling_only_lowers_heating_at_any_hour(holds):
    holds.save(prevent=False)
    assert not poll(holds, at(7), mode_id=3)
    assert not poll(holds, at(7), setpoint=19)
    for hour in (7, 12, 21):
        assert poll(holds, at(hour, 26)) == [("set_setpoint", 20)]
    holds.save(ceiling=None)
    assert not poll(holds, at(7, 28))


def test_automatic_starts_blocked_until_manual_on(holds):
    assert poll(holds, at(7, 26)) == [("set_power", False)]
    assert poll(holds, at(7, 28)) == [("set_power", False)]
    holds.manual(at(8, 28), "power", True)
    assert poll(holds, at(8, 28), power_on=False) == [("set_power", True)]
    assert poll(holds, at(9, 28)) == [("set_setpoint", 20)]
    assert poll(holds, at(7)) == [("set_power", False)]
    holds.save(prevent=False)
    assert poll(Holds(holds.db), at(8)) == [("set_setpoint", 20)]


def test_repeated_resets_back_off_without_missing_shutdown(holds):
    t = at(18)-180
    holds.manual(t, "power", True)
    for delta in (0, 60, 120):
        assert poll(holds, t+delta, power_on=False)
        assert not poll(holds, t+delta+10, power_on=False)
    assert holds.state(t+160)["paused"] == ["power"]
    assert poll(holds, at(18)) == [("set_power", False)]


def test_after_hours_hold_stops_at_midnight(holds):
    t = at(23) + 1800
    holds.manual(t, "power", True)
    holds.manual(t, "temp", 21)
    assert poll(holds, t+1200) == [("set_setpoint", 21)]
    assert poll(holds, t+1800) == [("set_power", False)]


def test_temperature_retry_budget_recovers(holds):
    holds.save(prevent=False)
    t = at(7)
    for delta in (0, 60, 120):
        assert poll(holds, t+delta)
    assert not poll(holds, t+590)
    assert poll(holds, t+600)


def test_cooling_floor_never_changes_mode(holds):
    t = at(11)
    holds.manual(t, "power", True)
    assert poll(holds, t, mode_id=3, setpoint=18) == [("set_setpoint", 22)]
    assert not poll(holds, t+120, mode_id=3, setpoint=24)
    assert not poll(holds, t+120, mode_id=2, setpoint=18)
    assert not poll(holds, t+120, mode_id=4, setpoint=18)
    holds.manual(t+120, "temp", 19)
    assert poll(holds, t+120, mode_id=3, setpoint=22) == [("set_setpoint", 19)]
    holds.manual(t+180, "temp", None)
    holds.save(floor=None)
    assert not poll(Holds(holds.db), t+180, mode_id=3, setpoint=18)


@pytest.mark.parametrize("month", [6, 12])
def test_edit_switch_off(holds, month):
    t = at(11, month=month)
    with pytest.raises(ValueError):
        holds.set_timer(t, minutes=30)
    holds.manual(t, "power", True)
    holds.manual(t, "temp", 21)
    for invalid in ({"at": "10:59"}, {"at": "00:01"}, {"minutes": 0},
                    {"minutes": 781}, {"at": "12:00", "minutes": 30}, {}, {"at": "oops"}):
        with pytest.raises(ValueError):
            holds.set_timer(t, **invalid)
    holds.set_timer(t, minutes=30)
    assert holds.state(t)["power_until"] == t + 1800
    holds.set_timer(t, at="15:45")
    end = at(15, month=month) + 45*60
    restored = Holds(holds.db)
    assert restored.state(end-1)["power"] is True
    assert poll(restored, end) == [("set_power", False)]
    assert restored.state(end)["temp"] == 21
    with pytest.raises(ValueError):
        restored.set_timer(end, minutes=15)


def test_edit_switch_off_after_hours(holds):
    now = at(23) + 1800
    holds.manual(now, "power", True)
    with pytest.raises(ValueError):
        holds.set_timer(now, at="00:31")
    with pytest.raises(ValueError):
        holds.set_timer(now, minutes=31)
    holds.set_timer(now, at="00:00")
    assert holds.state(now)["power_until"] == now + 30*60


@pytest.mark.parametrize("month", [6, 12])
def test_extend_daytime_timer_until_evening_or_midnight(holds, month):
    now = at(11, month=month)
    holds.manual(now, "power", True)
    assert holds.state(now)["power_until"] == at(18, month=month)
    holds.set_timer(now, at="19:00")
    assert holds.state(at(18, month=month))["power"] is True
    holds.set_timer(at(18, month=month), at="00:00")
    midnight = at(0, 30, month)
    assert holds.state(midnight-1)["power"] is True
    assert poll(holds, midnight) == [("set_power", False)]


def test_expiry_survives_read_only_database(holds):
    holds.manual(at(17), "power", True)
    holds.db.execute("PRAGMA query_only = ON")
    assert poll(holds, at(18)) == [("set_power", False)]
    assert holds.state(at(18))["shutdown"]
    holds.db.execute("PRAGMA query_only = OFF")
    assert not poll(holds, at(18), power_on=False)
    assert Holds(holds.db).data["power"] is None
