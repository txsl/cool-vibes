"""Loopback demo with an in-memory unit, simulated London clock and no BLE."""
import math
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

import uvicorn

import daikin_server as server
from holds import LONDON
from madoka_protocol import FAN_NAMES, MODE_NAMES, round_setpoint


class SimulatedUnit:
    filter_dirty = False
    device_info = {"model": "Local simulator"}

    def __init__(self):
        self.start = time.monotonic()
        self.base = datetime(2026, 12, 29, 11, 0, tzinfo=LONDON)
        self.online = True
        self.latest = dict(connected=True, power_on=False, mode_id=4, mode="Heat",
                           setpoint=23, heating_setpoint=23, cooling_setpoint=23,
                           min_setpoint=16, max_setpoint=32, room_temp=22,
                           outdoor_temp=8, fan_id=1, fan="Low", filter_dirty=False)

    def clock(self):
        return self.base.timestamp() + time.monotonic() - self.start

    async def refresh(self):
        return dict(self.latest) if self.online else {"connected": False}

    async def set_power(self, on):
        self.latest.update(power_on=on)

    async def set_setpoint(self, temp):
        t = round_setpoint(temp)
        self.latest.update(setpoint=t, heating_setpoint=t, cooling_setpoint=t)

    async def set_mode(self, mode):
        self.latest.update(mode_id=mode, mode=MODE_NAMES[mode])

    async def set_fan(self, speed):
        self.latest.update(fan_id=speed, fan=FAN_NAMES[speed])

    async def read_filter(self):
        return False

    async def disconnect(self):
        pass


def demo():
    unit = SimulatedUnit()
    store = server.HistoryStore(":memory:")
    for sample in range(288):
        i = sample / 2
        store.insert_sample(int(time.time()) - (288-sample)*300, {
            **unit.latest, "power_on": 18 <= i < 60 or i >= 116,
            "room_temp": round(21 + 1.5*math.sin((i-23)/17), 1)})
    panel = Path(__file__).with_name("web").joinpath("preview.html").read_text()
    page = server.PAGE.replace('<div class="stack">', '<div class="stack">'+panel)
    page = page.replace("setTimeout(poll,10000)", "setTimeout(poll,750)")
    app = server.build_app(unit, store, clock=unit.clock, page=page)

    @app.get("/demo")
    async def info():
        return {"time": datetime.fromtimestamp(unit.clock(), LONDON).strftime("%a %d %b · %H:%M"),
                "online": unit.online}

    @app.post("/demo/{action}")
    async def scenario(action: Literal["reset", "off", "close", "morning", "connection", "later"]):
        now = datetime.fromtimestamp(unit.clock(), LONDON)
        if action == "connection":
            unit.online = not unit.online
            unit.latest["connected"] = unit.online
        elif action == "off":
            await unit.set_power(False)
        elif action == "close":
            state = app.state.holds.state(unit.clock())
            if state["power"]:
                unit.base = datetime.fromtimestamp(state["power_until"], LONDON)
            else:
                unit.base = now.replace(hour=18, minute=0, second=0)
                if now.hour >= 18:
                    unit.base += timedelta(days=1)
            unit.start = time.monotonic()
        elif action == "later":
            unit.base += timedelta(minutes=10)
        else:
            if action == "morning":
                day = now if now.hour < 6 else now + timedelta(days=1)
                while day.weekday() >= 5:
                    day += timedelta(days=1)
                unit.base = day.replace(hour=6, minute=47, second=0)
                unit.start = time.monotonic()
            await unit.set_mode(4)
            await unit.set_setpoint(23)
            await unit.set_power(True)
        return await info()

    return app


if __name__ == "__main__":
    server.POLL_INTERVAL = 1
    uvicorn.run(demo(), host="127.0.0.1", port=18773, access_log=False)
