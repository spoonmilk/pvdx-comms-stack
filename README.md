# PVDX comms test

Testing for full comms between PVDXOs and GS protocols

| Folder | Repository | Branch | Contents |
|---|---|---|---|
| `gr-ccsds/` | `BrownSpaceEngineering/gr-ccsds` | `pvdx-comms-stack` | Ground stack: CFDP, SPP, USLP, PUSP, `pvdx_ground` program, and HackRF radio script |
| `PVDXosV2/` | `BrownSpaceEngineering/PVDXosV2` | `radio-task` | Flight OS |
| `flatsat-hil/` | `BrownSpaceEngineering/PVDX-flatsat-hil` | `soak-radio` | Flatsat tester and hardware-in-the-loop code, used by the soak test |

Clone and recurse submodules.

## Requirements

- `g++` with C++20 (tested with GCC 16), `gcc`, `make`, `python3`
- GNU Radio 3.10 with gr-osmosdr, and `numpy`
- `hackrf` tools and one HackRF One

## Test w/o hardware

1. `make test`. runs the CFDP and SPP tests, flight-vector test, and offline runthrough
2. `make radio-test` sends bursts through GNU Radio modulator and demodulator in software

Each command ends with a PASSED line. If a line says FAILED, see the logs in `gr-ccsds/stack/build/out/`.

## Full test: HackRF to the PVDX board

### 1. Flight side

1. `make flight`.
2. Start `JLinkGDBServer`
3. Flash and run: `cd PVDXosV2 && make connect`
4. In another terminal, watch the satellite logs: `cd PVDXosV2 && python3 scripts/rtt_logs.py`.

### 2. Ground side

1. Connect the HackRF and check it with `hackrf_info`.
2. Start the radio `make radio CALLSIGN=<your callsign>`
3. In another terminal, run `make ground`.

The ground station does these steps:

1. Ipens the link with PUSP (SYN, SYN_ACK, SRT).
2. It uplinks a command file with SET_UNIX_TIME and SEND_PHOTO 1, with CFDP Class 2 on VC 4.
3. It waits for the downlinked image.

The ground station writes the image and its logs to `ground_out/`. To ask for more images, run `make ground PHOTOS=3`. To see every option, run `gr-ccsds/stack/bin/pvdx_ground --help`.

### One direction tests

| Command | Ground transmits | Ground receives | Passes when |
|---|---|---|---|
| `make downlink-test` | No | Yes | The ground decodes a satellite telemetry beacon |
| `make uplink-test` | Yes | Not needed | The satellite RTT log shows the SYNs (see below) |

`make downlink-test` waits up to 150 s. The satellite only sends beacons while it has no link: a 10 s burst about once a minute, on VC 2. Each burst repeats one frame, so USLP prints a "Frame loss detected" warning for each repeat. This warning is expected. To wait longer, run `gr-ccsds/stack/bin/pvdx_ground --mode downlink --listen <seconds>`.

`make uplink-test` sends 20 PUSP SYN bursts, one a second. It does not wait for replies, so a ground receive problem cannot hide a transmit problem. In the satellite RTT log, look for these lines:

- `Radio: SYN for a UHF pass` for the first SYN
- `Radio: SYN in SYN_RECV, the ground restarted the link` for each SYN after it

If the satellite is in the middle of a beacon burst, it misses the SYNs of those 10 s. This is expected.

## Don't be dumb

If you transmit on open air, put in your callsign

## Soak test

`soak/` runs the flatsat for days with no resets: a simulated orbit through the flatsat-hil tester, monitors on
everything the flatsat logs, and a ground pass over the HackRF in each pass window (`pvdx_trx.py` and `pvdx_ground`).
See `soak/README.md`.

```bash
make soak-test                  # offline: the monitors, and the ground station against a simulated satellite
make soak SOAK_ARGS="--hours 24"
```
