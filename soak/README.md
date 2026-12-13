# Flatsat soak test

A run of days to weeks with no resets: the satellite has to keep running on its own. `soak/run.py` plays a simulated
orbit to the flatsat through the tester, records everything the flatsat logs, runs monitors over it, and, with the
radio on, runs a ground pass in each pass window over the HackRF. It only reads RTT, which doesn't disturb the target,
and never resets or halts either board, so every reset it sees is one the satellite did.

It is flatsat-hil's soak (`soak-radio` branch) with a different ground station:

| Part | From |
|---|---|
| Runner, monitors, reports, schedule, uplink rotation (`run.py`, `monitors.py`, `report.py`, `schedule.py`, `uplinks.py`) | flatsat-hil `soak/`, copied here |
| Tester, flatsat log over J-Link, orbit models, telemetry decoder, uplink builder (`hil/lib/`) | the `flatsat-hil` submodule, used in place |
| Ground station (`station.py`) | new: `pvdx_trx.py` on the HackRF and gr-ccsds's `pvdx_ground` |

## Setup

- **Flatsat and tester** as for the HIL suite (`flatsat-hil/hil/README.md`): the real batteries and charger on the
  flatsat, the tester wired, a J-Link on each. Set `HIL_FLATSAT_JLINK` and `HIL_TESTER_JLINK` to the probes' serial
  numbers. The tester must be connected when the runner starts.
- **Firmware:** build from `PVDXosV2` (the checkout the ground reads, see below), flash with `make flash_to_mram`, and
  wait for "golden copy written from flash" before anything else.
- **Radio:** the HackRF on the flatsat's UHF port by coax, through about 40 dB of attenuators (as for `make ground`),
  HackRF amps off. Every transmission identifies as AC1VL: `pvdx_trx.py` sends the callsign in Morse and refuses any
  frame without it, and the station refuses any other `[radio] callsign`.
- **Python:** an interpreter with `flatsat-hil/hil/requirements.txt` (`PYTHON=...`), and one with GNU Radio and
  gr-osmosdr for `pvdx_trx.py` (`[radio] trx_python`, `trx_pythonpath`).
- **Build:** `make` in the repository root builds `pvdx_ground` and `sat_sim`.

`PVDX_ROOT` defaults to this repository's `PVDXosV2`. The ground builds PVDXos's own SPP, USLP, uplink parser and
telemetry serializer from it, so it must be the checkout the flatsat's build came from; the runner warns when the
build's commit differs.

## Running

    make soak SOAK_ARGS="--hours 24"           # start.sh: a new run, or resume soak/runs/current, under caffeinate
    python soak/run.py --hours 1 --config my.toml   # foreground; Ctrl-C ends it cleanly
    python soak/run.py --resume soak/runs/<id>      # carry on after a restart
    python soak/run.py --replay rtt.log             # monitors over a recorded log, offline
    make soak-test                                  # offline tests (below)

Settings are TOML files here, picked with `--config` and copied into the run directory (as its `config.toml`) when a
run starts:

| Config | Run |
|---|---|
| `multiday_soak.toml` (the default) | The multi-day soak: a 95-minute orbit and every uplink command in turn |
| `bench_1h.toml` | A one-hour bench run: a 20-minute orbit and a pass every 10 minutes |
| `setup_check_10min.toml` | A 10-minute check of the setup: two passes (`send_photo`, then `adcs_detumble`) |
| `downlink_demo_10min.toml` | A display bitmap, a photo of it and an IV sweep, downlinked: a pass every 150 s |

For another short bench run, copy one and change `[orbit] period_s`, `[passes]` and `[radio.commands] rotation`.
For an unattended
run, edit `com.pvdx.flatsat-soak.plist` and load it with `launchctl`: it starts `start.sh` at login and restarts it if
the runner crashes, and the run resumes from its checkpoint.

## The ground station (`station.py`)

- Starts `pvdx_trx.py --callsign AC1VL --tx-samp-rate 8e6 --tx-if-gain 20 --timing` and keeps it running. If it
  exits or loses the HackRF (it does when the flatsat is power-cycled), that's a `radio` warn event, and it restarts
  after `restart_after_s`.
- Between passes, runs `pvdx_ground --mode listen`. Every beacon goes to `beacons.jsonl`, is decoded with PVDXos's
  telemetry layout (`telemetry.jsonl`) and goes to the `radio`, `uplink` and `telemetry` monitors.
- In each pass window, stops the listener and runs one `pvdx_ground` pass: it opens the link, uplinks that pass's
  command file (`uplinks.plan()`, `--uplink-file`), and receives the files the commands ask for (`--receive`), all
  within the window (`--pass-s`). Its `pass.json` becomes the pass report for the monitors and a line of
  `passes.jsonl`.

`pvdx_ground` doesn't measure signal power, frequency offset or FEC (the link has none), so those metrics stay empty.

## Monitors and results

See flatsat-hil's `hil/README.md` ("Soak test") for every monitor and rotation step; they are unchanged. In short, a
fail event is: a log silence, an uncommanded reset, a fatal or dropped log lines, a state held too long, no perovskite
sweep, a low battery, a magnetorquer braking or the burn pin high, a beacon gap of more than 2.5 periods, a pass the
satellite doesn't answer, an uplink not finished, or a command whose effect never shows.

Results go in `soak/runs/<id>/` (ignored by git): `summary.md`, `daily/`, `events.jsonl`, `metrics.csv`, the flatsat
log (`rtt-YYYYMMDD.log`), and from the ground station `beacons.jsonl`, `telemetry.jsonl`, `frames.jsonl`,
`passes.jsonl`, `passes/<n>/` (uplink file, `pass.json`, `pvdx_ground` output, received files), `listen/` and
`trx.log`. A live run exits 0 when it ends as asked, whatever it found: read `summary.md`.

`EXPECTED_FAILURES.md` lists what the radio phase is known to report, and why.

## Known issues for a soak on `radio-task`

- **Log volume.** A DEVBUILD logs at DEBUG, and the RTT buffer (16 KB, skip mode) drops lines when the reader falls
  behind, which the `log` monitor fails on. `radio-task` has no build-time override of `DEFAULT_LOG_LEVEL` (flatsat-hil's
  `soak-radio` PVDXos change added one): use a release-level log, or allowlist the drops, for a long run.
- **Downlink CRC loss** on the cable (about 20% of long frames on 2026-12-06): passes finish through CFDP re-sends,
  but a photo takes a few minutes. Keep `[passes] pass_s` at 600 s or more.
- **The uplink's Finished says "incomplete"** for every uplink (firmware bug, `EXPECTED_FAILURES.md` 6): one warn.

## Offline tests

`make soak-test` runs, with no hardware (UDP ports 5000 and 5001 must be free, so stop `pvdx_trx.py`):

- `gr-ccsds/stack` `make cli-test`: `pvdx_ground`'s listen mode, uplink files, receive, JSON, deadline and SIGTERM
  against `sat_sim`, a simulated satellite on the radio script's ports.
- `soak/tests/test_monitors.py`: the monitors against crafted logs.
- `soak/tests/test_station.py`: the station with the real runner, `pvdx_ground` and `sat_sim` sending beacons from
  PVDXos's serializer: two passes, each with an uplink and a file back.
