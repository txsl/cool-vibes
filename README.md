# Office Aircon — Daikin BRC1H ("Madoka") web control

A small Python service that turns a single phone-only Daikin BRC1H wall controller
into a **shared web app** anyone in the office can open to see and adjust the
aircon. It runs on a Mac (e.g. an always-on Mac mini), holds one persistent
Bluetooth Low Energy (BLE) connection to the controller, and serves a control
page over the local network.

This sidesteps the usual limitation where only one phone can pair with the unit
at a time: the server owns the single BLE link, and everyone shares it through
the web page.

## How it works

The BRC1H exposes an emulated UART-over-BLE protocol (reverse-engineered by
Benjamin Lafois and implemented in [pymadoka](https://github.com/mduran80/pymadoka)).
This project talks that protocol directly — no cloud, no Daikin account, no WiFi
adapter required.

```
Browser (phone/laptop)  ──HTTP──►  daikin_server.py  ──BLE──►  BRC1H controller ──►  AC unit
        (office LAN)                  (on the Mac mini)            (in the room)
```

## Files

| File | Purpose |
|------|---------|
| `daikin_server.py` | The web server + BLE bridge. This is the thing you run. |
| `holds.py` | Shared power and temperature holds, morning preferences and correction limits. |
| `brc1h_spike.py`   | A read-only connectivity tester. Use it once to scan for units and complete pairing, and any time you need to debug the BLE link. |
| `madoka_protocol.py` | Shared BLE protocol: constants + pure encode/decode helpers, used by both scripts. |
| `requirements.txt` | Python dependencies. |
| `tests/` | pytest suite (protocol, storage, endpoints). Install `requirements-dev.txt`, run `pytest`. |
| `debug_setpoint.sh` | Runs the server and prints the `set_setpoint` trace on exit — for diagnosing temperature writes. Must run from a graphical login (Bluetooth is denied over SSH). |
| `probe_range.sh` | Drives a running server's HTTP API to discover which setpoints the controller accepts, prints the min/max, and restores your value. Safe to run over SSH. |

## Requirements

- A Mac with Bluetooth (tested on macOS via CoreBluetooth).
- Python 3.10+.
- A Daikin BRC1H controller with Bluetooth enabled in its on-device menu.

## Setup

```bash
# 1. (recommended) create a virtual environment
python3 -m venv .venv
source .venv/bin/activate

# 2. install dependencies
pip3 install -r requirements.txt
```

### First-time pairing

The Mac must be **bonded** (paired) to the controller once before the server can
talk to it. Use the spike script to find your unit and pair:

```bash
# list all nearby controllers with signal strength
python3 brc1h_spike.py --scan --timeout 15

# connect to the office unit (use the address from the scan) and complete pairing
python3 brc1h_spike.py --address <ADDRESS>
```

When prompted, start pairing on the controller's Bluetooth menu (it shows a PIN),
accept the macOS "Bluetooth Pairing Request" banner (top-right of the screen),
and enter the PIN. After this one-time step, connections are silent.

A successful run prints the current power state, mode, setpoint and room
temperature.

> On macOS, BLE devices are identified by a CoreBluetooth UUID, not a MAC address,
> so the "address" you pass will look like `XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX`.

## Local preview without Bluetooth

With the runtime dependencies installed, run `python3 preview.py` and open
[the simulator](http://127.0.0.1:18773/). It binds only to loopback, uses an
in-memory database and never creates a Bluetooth controller. Restart to reset.

Choose **Simulate heating at 23°C** while off, then again after switching on
from the office page. Try **Jump to switch-off** to end the daytime hold and **Next
morning at 23°C** to test an external start. The demo checks every second.
The chart uses sample data and real elapsed time. Only the hold rules use the
simulated London clock.

## Running the server

Put the controller's address in a `.env` file once — it is gitignored, so this
deployment's settings stay out of the repo:

```bash
cp .env.example .env
$EDITOR .env          # set DAIKIN_ADDRESS=<the address from --scan>
```

```bash
python3 daikin_server.py
```

`--address` still works and overrides `.env`; a `DAIKIN_ADDRESS` already set in
the environment wins over the file too. Reading `.env` in-process is what makes
the LaunchAgent below work: launchd starts the server with a minimal
environment and never sources your shell profile, so an exported variable would
not reach it.

The default port is **80**, and it needs no `sudo`: since macOS 10.14 an
ordinary user can bind ports below 1024 on the wildcard address, which is what
the default `--host 0.0.0.0` binds. Only a specific address (e.g.
`--host 127.0.0.1`) still needs root, and the server says so and exits before
touching Bluetooth. Don't run it under `sudo` — CoreBluetooth's Bluetooth grant
is tied to your login session, and running as root can lose it.

Then find the Mac's LAN IP and open the page from any office device:

```bash
ipconfig getifaddr en0        # prints the Mac's IP
# open http://<that-ip>/ in a browser
```

Options:

| Flag | Default | Meaning |
|------|---------|---------|
| `--address` | `$DAIKIN_ADDRESS`, else `.env` | BLE address / CoreBluetooth UUID of the controller (required, from any of the three) |
| `--host` | `0.0.0.0` | Bind address (all interfaces) |
| `--port` | `80` | Port to serve on (no root needed on the default `--host`) |
| `--db` | `<repo>/aircon_history.db` | SQLite file for the logged history time series |
| `--log-file` | `<repo>/logs/daikin.log` | Rotating log file (daily, ~6 months kept) |
| `--selftest` | — | Run offline protocol-encoding checks and exit |

The web page shows room temperature and lets you change power, target
temperature, mode (Cool/Heat/Auto/Fan/Dry) and fan speed, auto-refreshing every
10 seconds. The target is set by dragging the arc or with the − / + buttons, in
whole degrees (this unit rejects half-degree setpoints), within the min/max the
controller reports for the current mode. Below the controls, a small chart shows
the last 24 hours.

A background poller logs status to SQLite, and a **`/history`** page (linked from
the control page) charts room temperature, the target setpoint and the mode
while running over the last 1h / 6h / 24h / 3d / 7d, with summary stats and a
hover readout. Choose **Custom** for one London date or a range up to 31 days.
Leave times blank for whole days. A specific end time is exclusive. When the
clocks go back, an ambiguous input time means its first occurrence.
The controller reports whole degrees. The room line is a centred 15-minute
average of available readings within the range. Hover or tap to see both.

Status shown to web clients comes from the poller's cache, so
multiple viewers don't each trigger a Bluetooth read.

The pages live in `web/src/` (two pages plus shared CSS and JS). After editing
them, run `python3 web/build.py` to regenerate `web/dist/`, which the server
serves, and commit both.

## Shared controls

The office page stores choices in the history database. Everyone sees the same
holds, even after closing the page or restarting the server. Times use Europe/London.

- **Prevent automatic starts** is on by default. Unless someone has turned
  the unit on from this page, the next poll turns it off. This includes wall
  controls and a unit already running when the server starts. The controller
  cannot tell who issued a change. Turn this preference off under **Office
  settings** to allow external starts when no power hold is active.
- Power changes default to 6 pm. Evening changes default to one hour
  or midnight, whichever comes first. An on hold ends by switching off. An off hold expires without
  turning anything on. Pending shutdown retries for up to six hours after expiry.
- Choose **Change** beside the switch-off time to set 15, 30, 60 or 120
  minutes from now, or enter an exact London time. The latest switch-off is
  midnight (00:00). Use the power switch to stop early. This changes only
  the current on hold. `POST /api/timer` accepts `{"minutes":30}` or `{"at":"15:45"}`.
- **Heating limit** defaults to 20°C at all hours. It lowers higher Heat
  setpoints and leaves lower ones alone. **Minimum cooling target** defaults
  to 22°C and raises lower targets in Cool mode. Neither applies in Auto.
  Cool Vibes sends mode commands only on explicit request. A manual
  temperature takes priority until its own timer expires, even above the limit.
  It never starts the unit. Mode and fan changes are one-off.
- The poller checks every ten seconds. Repeated automatic writes for the same
  setting are limited to one per minute and three per ten minutes. Shutdown has
  a separate budget. Keep other thermostat automations disabled during use.

The page sends `hold: true` with `POST /api/power` and `POST /api/setpoint`.
One-off API writes conflicting with a hold or start prevention return HTTP 409.
`GET /api/status` includes `holds` and `start_target`. POST JSON to `/api/cancel`
with `{"key":"power"}` or `{"key":"temp"}`, `/api/heating` with `{"ceiling":20}`
`/api/cooling` with `{"floor":22}` (null disables either limit), and `/api/prevention` with `{"enabled":true}` or false.

## Stopping safely

**Important:** stop the server with a single `Ctrl+C` and wait for it to print:

```
Disconnected cleanly. Safe to close this window now.
```

That ensures the BLE link is torn down gracefully. An *improper* disconnect has
been reported to wedge the controller until the AC unit is power-cycled at the
isolator. So:

- **Do** press `Ctrl+C` once and wait for the "Disconnected cleanly" message.
- **Don't** press `Ctrl+C` twice, `kill -9` the process, or close the terminal /
  let the Mac sleep mid-connection. (A plain `kill <pid>` / SIGTERM is fine — it
  shuts down gracefully like `Ctrl+C`.)

## Headless / remote Mac mini setup

You can run this unattended on an always-on Mac mini, but there's one
catch: **the first-time Bluetooth pairing must be done from a graphical login
session**, because the pairing PIN prompt is a macOS window-server dialog. It
cannot be completed over plain SSH. After that one-time bond, everything else can
be managed remotely.

1. **Pair once via a graphical session.** Enable Screen Sharing
   (System Settings → General → Sharing → Screen Sharing), connect to the mini,
   and run the pairing step from the [first-time pairing](#first-time-pairing)
   instructions above. Accept the banner and enter the PIN. The bond persists
   across reboots, so this is a one-time step.

2. **Enable automatic login** (System Settings → Users & Groups → Automatically
   log in as …) so the user session — which CoreBluetooth needs — is always active.
   macOS won't offer this while FileVault is on; without it, someone has to log
   in after every reboot before the server can start.

3. **Prevent sleep.** A sleeping Mac currently fails to reconnect to the
   controller (see Known issues). Disable sleep:

   ```bash
   sudo pmset -a sleep 0 displaysleep 10 disablesleep 1
   ```

   (or wrap the server in `caffeinate -s`).

4. **Run it as a LaunchAgent** so it starts at login and restarts on failure. A
   template is provided at [`deploy/com.example.daikin-aircon.plist`](deploy/com.example.daikin-aircon.plist).
   Edit the paths inside it (the address comes from `.env`, so the template
   carries no site-specific values), then:

   ```bash
   cp deploy/com.example.daikin-aircon.plist ~/Library/LaunchAgents/
   launchctl load -w ~/Library/LaunchAgents/com.example.daikin-aircon.plist
   # logs go to ~/Library/Logs/daikin-aircon.log
   ```

   **Load it while you can see the Mac's screen.** launchd runs the Python
   interpreter directly, so macOS asks again whether *python3* may use Bluetooth
   — Terminal's grant from the pairing step doesn't carry over. Until someone
   clicks Allow, the server sits at `Connecting to …` with no error and
   `/api/status` reports `connected: false`. The grant belongs to the
   interpreter's resolved path, so rebuilding the venv on a different Python
   asks again.

   Unloading it sends `SIGTERM`, which the server handles as a clean BLE
   disconnect:

   ```bash
   launchctl unload -w ~/Library/LaunchAgents/com.example.daikin-aircon.plist
   ```

   Use a **LaunchAgent** (per-user), not a system LaunchDaemon — CoreBluetooth
   does not work reliably outside a logged-in user session.

## Notes & limitations

- While the server holds the connection, phones running the Daikin Madoka app
  cannot connect to that unit — this is the intended "one shared controller" model.
- There is no authentication: anyone on the office network can open the page. It
  is meant for a trusted LAN.
- BLE is short-range; keep the Mac within Bluetooth range of the controller.

## Known issues / TODO

- [x] **Temperature changes don't apply.** Two causes, both fixed:
  1. `SetSetpoint` only carried the cooling/heating values, so the controller
     acked and ignored it. It now sends the full setpoint field block (range
     flag, setpoint mode, and all min/max limits), matching pymadoka's
     `SetPointStatus`, and reads the current pair first so it changes only the
     active mode's setpoint (heating in Heat, cooling otherwise) and preserves
     the other.
  2. This unit only accepts **whole-degree** setpoints — half-degree values
     (e.g. 21.5) were silently rejected, leaving it on the previous whole
     degree. The web `+`/`-` buttons now step by 1 °C and the server snaps any
     target to the nearest whole degree. Confirmed against the hardware via the
     re-read in `debug_setpoint.sh`.
- [ ] **Add swing / louver controls** *(needs a fresh BLE capture).* The swing
  command is **not documented in any public source** — not pymadoka, the blafois
  reverse-engineering notes, the Home Assistant integration, or the OpenHAB
  binding. The blafois notes state the function list is incomplete and that the
  Madoka app's privileged "operator" mode has un-reversed functions; airflow
  direction is likely one of them. Implementing this requires capturing the
  Madoka phone app's BLE traffic while toggling the louver, then decoding the
  command id/payload — it can't be derived from existing code.
- [ ] **Reconnect after the Mac sleeps.** After the Mac wakes from sleep the
  server fails to re-find the controller and gets stuck, e.g.:

  ```
  Connecting to <ADDRESS> ...
  status read failed: Controller <ADDRESS> not found. It may be connected to
  a phone (close the Madoka app) or out of Bluetooth range.
  ```

  Needs a more robust reconnect/re-scan loop after wake (and, for an always-on
  Mac mini, prevent sleep — e.g. `caffeinate` or Energy Saver settings).
- [x] **Write logs to a file.** Logs now also go to a rotating file (daily, ~6
  months kept) at `<repo>/logs/daikin.log` by default — anchored to the repo so
  it works regardless of working directory; override with `--log-file`. Console
  logging is unchanged.
- [x] **Survey what data the controller exposes, and log it over time.** A
  background poller (every 10s) is now the single BLE reader: it caches status
  (served to web clients without a per-request BLE read) and logs samples to
  SQLite (every 60s or on change). A `/history` page charts room temperature and
  the target setpoint over 6h/24h/3d. The survey found the controller exposes
  power, mode, setpoint(+limits), fan, indoor temp, filter status, eye-brightness
  (writable), and model/firmware; **outdoor temp reads as n/a on this unit**, and
  **humidity, CO2/air-quality, and energy/power are not available** in the
  protocol. Runtime hours need an extra request (see below).
- [x] **Runtime/operation hours — investigated, not available on this unit.**
  `GetOperationHours 0x0112` needs an *arg'd* request listing the counter fields
  (unit `0x02`=0, fields `0x40`–`0x48`) per the OpenHAB binding. Built and tested
  the request/decoder, but this controller answers with every counter at **size
  0** ("unsupported"), so there's nothing to log — same bucket as outdoor temp /
  CO2 / energy. The request + little-endian parser would work on a unit that does
  report them. The counters *might* be gated behind the controller's privileged/
  "operator" mode (`0x4112`), which we chose not to poke (it's a state-changing,
  only-partially-reversed write).
- [ ] Single unit only. Multi-room support (one card per controller) — *de-prioritised for now.*
- [x] Factored the shared BLE protocol (constants + pure encode/decode helpers)
  out of the two scripts into `madoka_protocol.py`, with a pytest suite covering
  protocol, storage, and endpoints.
- [ ] **Grow this into an office dashboard.** Generalise the single-purpose
  aircon app into a broader office dashboard that collects and visualises more
  than just the AC. Each source below is a separate integration (not from the
  BRC1H) feeding the same time-series/history model and UI:
  - **Network data usage** — bandwidth/throughput from the office router or
    gateway (SNMP or the router's API), charted over time.
  - **LLM token usage** — API token consumption (e.g. Anthropic usage) per
    day/project for cost visibility.

  Implies refactoring the current temp/setpoint history into one "panel" among
  several, with storage and a UI that aren't aircon-specific.

## Credits

- BLE protocol reverse-engineering: [Benjamin Lafois — Daikin-Madoka-BRC1H-BLE-Reverse](https://github.com/blafois/Daikin-Madoka-BRC1H-BLE-Reverse)
- Reference implementation: [pymadoka](https://github.com/mduran80/pymadoka)
- BLE library: [bleak](https://github.com/hbldh/bleak)
