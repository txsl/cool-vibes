"""Shared, London-time overrides for the office controller."""
import json
import logging
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from madoka_protocol import MODE_HEAT, MODE_IDS

LONDON = ZoneInfo("Europe/London")
log = logging.getLogger("daikin")


class Holds:
    def __init__(self, db):
        self.db = db
        db.execute("CREATE TABLE IF NOT EXISTS preferences (id INTEGER PRIMARY KEY, data TEXT)")
        row = db.execute("SELECT data FROM preferences WHERE id=1").fetchone()
        self.data = {"power": None, "temp": None, "ceiling": 20, "floor": 22, "prevent": True,
                     "power_until": 0, "temp_until": 0, "shutdown": False}
        if row:
            saved = json.loads(row[0])
            # Older previews stored daily holds without an expiry timestamp.
            for key in self.data.keys() & saved.keys():
                if key not in ("power", "temp") or key + "_until" in saved:
                    self.data[key] = saved[key]
        self.dirty = False
        self.attempts = {"power": [], "temp": [], "shutdown": []}

    def save(self, *, automatic=False, **changes):
        updated = {**self.data, **changes}
        if not self.dirty and updated == self.data:
            return
        try:
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO preferences VALUES (1,?)",
                                (json.dumps(updated),))
        except sqlite3.Error:
            if not automatic:
                raise
            # A full disk must not leave the AC running. Retry on the next poll.
            if not self.dirty:
                log.exception("Could not persist timer expiry")
            self.dirty = True
        else:
            self.dirty = False
        self.data = updated

    def state(self, now):
        local = datetime.fromtimestamp(now, LONDON)
        if self.data["power"] is not None and now >= self.data["power_until"]:
            self.save(automatic=True, shutdown=self.data["power"] and now < self.data["power_until"] + 6*3600,
                      power=None)
            self.attempts["power"].clear()
        if self.data["shutdown"] and now >= self.data["power_until"] + 6*3600:
            self.save(automatic=True, shutdown=False)
        if self.data["temp"] is not None and now >= self.data["temp_until"]:
            self.save(automatic=True, temp=None)
            self.attempts["temp"].clear()
        power = self.data["power"]
        if self.data["shutdown"] or (power is None and self.data["prevent"]):
            power = False
        return {**self.data, "now": now, "latest_off": self.midnight(now), "desired_power": power, "evening": local.hour >= 18,
                "paused": [key for key, times in self.attempts.items()
                           if len(times) >= 3 and now - times[0] < 600]}

    @staticmethod
    def midnight(now):
        local = datetime.fromtimestamp(now, LONDON)
        return (local + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0).timestamp()

    @staticmethod
    def deadline(now):
        local = datetime.fromtimestamp(now, LONDON)
        close = local.replace(hour=18, minute=0, second=0, microsecond=0).timestamp()
        return close if now < close else min(now + 3600, Holds.midnight(now))

    def set_timer(self, now, *, minutes=None, at=None):
        """Change only the current on hold. Never start an idle unit."""
        if self.state(now)["power"] is not True:
            raise ValueError("The on timer has ended.")
        if (minutes is None) == (at is None):
            raise ValueError("Choose a duration or a switch-off time.")
        if minutes is not None:
            if not 1 <= minutes <= 1440:
                raise ValueError("Invalid duration.")
            until = now + minutes * 60
        else:
            local = datetime.fromtimestamp(now, LONDON)
            try:
                chosen = datetime.strptime(at, "%H:%M").time()
            except ValueError:
                raise ValueError("Enter a time in hours and minutes.") from None
            end = datetime.combine(local.date(), chosen, tzinfo=LONDON)
            if chosen.hour == chosen.minute == 0:
                end += timedelta(days=1)
            until = end.timestamp()
            if datetime.fromtimestamp(until, LONDON) != end:
                raise ValueError("That time does not exist in London today.")
        if not now < until <= self.midnight(now):
            raise ValueError("Choose a later time today or 00:00 for midnight.")
        self.save(power_until=until)

    def manual(self, now, key, value):
        self.state(now)
        until = self.deadline(now)
        self.attempts[key].clear()
        changes = {key: value, key + "_until": until if value is not None else 0}
        if key == "power":
            self.attempts["shutdown"].clear()
            changes["shutdown"] = False
        self.save(**changes)

    @staticmethod
    def target(s, status):
        """Resolve a manual choice first, then the limit for the reported mode."""
        actual = status.get("setpoint")
        if actual is None or status.get("mode_id") not in (MODE_IDS["auto"], MODE_IDS["cool"], MODE_HEAT):
            return None
        target = s["temp"]
        if target is None and status["mode_id"] == MODE_HEAT and s["ceiling"] is not None:
            target = min(actual, s["ceiling"])
        elif target is None and status["mode_id"] == MODE_IDS["cool"] and s["floor"] is not None:
            target = max(actual, s["floor"])
        if target is not None and status["min_setpoint"] <= target <= status["max_setpoint"]:
            return target
        return None

    async def enforce(self, controller, status, now):
        """Use only a fresh poll. Correct one mismatch, then verify on the next poll."""
        if self.dirty:
            self.save(automatic=True)
        s = self.state(now)
        if not status.get("connected") or status.get("power_on") is None:
            return
        power = s["desired_power"]
        if s["shutdown"] and not status["power_on"]:
            self.save(automatic=True, shutdown=False)
            self.attempts["shutdown"].clear()
            return

        if power is not None and power != status["power_on"]:
            key, target, write = "power", power, controller.set_power
        else:
            target = self.target(s, status)
            if not status["power_on"] or target is None or target == status["setpoint"]:
                return
            key, write = "temp", controller.set_setpoint

        # Give shutdown its own budget even after repeated daytime resets.
        times = self.attempts["shutdown" if s["shutdown"] else key]
        times[:] = [t for t in times if now - t < 600]
        if len(times) >= 3 or (times and now - times[-1] < 60):
            return
        times.append(now)
        log.info("Automatic %s correction to %s", key, target)
        await write(target)
