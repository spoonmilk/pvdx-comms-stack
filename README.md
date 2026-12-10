# PVDX comms test

This repository runs the full PVDX communications test: the ground station against the satellite. It pins the two repositories involved as git submodules:

| Folder | Repository | Branch | Contents |
|---|---|---|---|
| `gr-ccsds/` | `BrownSpaceEngineering/gr-ccsds` | `pvdx-comms-stack` | Ground stack: CFDP, SPP, USLP, PUSP, the `pvdx_ground` program, and the HackRF radio script |
| `PVDXosV2/` | `BrownSpaceEngineering/PVDXosV2` | `radio-task` | Flight OS |
| `flatsat-hil/` | `BrownSpaceEngineering/PVDX-flatsat-hil` | `soak-radio` | Flatsat tester and hardware-in-the-loop code, used by the soak test |

## Get the code

Clone with the submodules:

```bash
git clone --recurse-submodules <url of this repository>
cd pvdx-comms-test```

## Requirements

Ground side, on Linux:

- `g++` with C++20 (tested with GCC 16), `gcc`, `make`, `python3`
- GNU Radio 3.10 with gr-osmosdr, and `numpy`, for the radio script
- `hackrf` tools and one HackRF One, for the radio test

Flight side:

- The ARM toolchain, SEGGER J-Link tools, and a PVDX board.

## Test without hardware

Run these from this folder. Neither needs a radio or a board.

1. Run `make test`. This runs the CFDP and SPP tests, the flight-vector test and the offline runthrough. It takes about 2 minutes.
2. Run `make radio-test`. This sends bursts through the GNU Radio modulator and demodulator in software.

The flight-vector test compiles the real flight parsers from `PVDXosV2/src` on the host. It feeds them frames that the ground stack built, so it checks both sides against each other. The offline runthrough moves an uplink file and a 1.25 MB image between the ground stack and a simulated satellite, with and without frame loss.

Each command ends with a PASSED line. If a line says FAILED, see the logs in `gr-ccsds/stack/build/out/`.

## Full test: HackRF to the PVDX board

### 1. Flight side

1. Build the flight image: `make flight`. This runs `make` in `PVDXosV2/`.
2. Start `JLinkGDBServer` (target `ATSAMD51P20A`, interface `SWD`, port 2331).
3. Flash and run: `cd PVDXosV2 && make connect`. Then enter `c` in GDB to continue.
4. In another terminal, watch the satellite logs: `cd PVDXosV2 && python3 scripts/rtt_logs.py`.

Steps 2 to 4 come from "Building and Running" in `PVDXosV2/README.md`. Read it for Windows and WSL.

### 2. Ground side

1. Connect the HackRF and check it with `hackrf_info`.
2. Start the radio and leave it running: `make radio CALLSIGN=<your callsign>`. See "Open-air rules" below.
3. In another terminal, run the ground station: `make ground`.

The ground station does these steps:

1. It opens the link with PUSP (SYN, SYN_ACK, SRT).
2. It uplinks a command file with SET_UNIX_TIME and SEND_PHOTO 1, with CFDP Class 2 on VC 4.
3. It waits for the downlinked image.

The ground station writes the image and its logs to `ground_out/`. To ask for more images, run `make ground PHOTOS=3`. To see every option, run `gr-ccsds/stack/bin/pvdx_ground --help`.

### One direction at a time

Test each direction alone before the full test. Each command needs the radio running (`make radio`) and the board running (section 1).

| Command | Ground transmits | Ground receives | Passes when |
|---|---|---|---|
| `make downlink-test` | No | Yes | The ground decodes a satellite telemetry beacon |
| `make uplink-test` | Yes | Not needed | The satellite RTT log shows the SYNs (see below) |

`make downlink-test` waits up to 150 s. The satellite only sends beacons while it has no link: a 10 s burst about once a minute, on VC 2. Each burst repeats one frame, so USLP prints a "Frame loss detected" warning for each repeat. This warning is expected. To wait longer, run `gr-ccsds/stack/bin/pvdx_ground --mode downlink --listen <seconds>`.

`make uplink-test` sends 20 PUSP SYN bursts, one a second. It does not wait for replies, so a ground receive problem cannot hide a transmit problem. In the satellite RTT log, look for these lines:

- `Radio: SYN for a UHF pass` for the first SYN
- `Radio: SYN in SYN_RECV, the ground restarted the link` for each SYN after it

If the satellite is in the middle of a beacon burst, it misses the SYNs of those 10 s. This is expected.

If both one-way tests pass but the full test fails, the problem is in PUSP turn changes or CFDP, not in the radio path.

### What success looks like

- The ground station prints `uplink of N octets acknowledged`, then `photo 1 written to ground_out/...`.
- The satellite log shows the received uplink and its commands, then the CFDP put of the image.

If the satellite does not answer SYN, check these first:

- The frequency: both sides use 437.765 MHz. To change the radio's frequency, run `python3 gr-ccsds/USLP/GNURadioFiles/pvdx_trx.py --freq <Hz>`.
- The radio script's terminal: each batch of bursts prints a "sent" line.
- The gains in `pvdx_trx.py --help`. The RX RF amplifier is always off (`--rx-gain 0`; 14 would turn it on, and the HackRF input limit is -5 dBm). The other RX gains come from the working flowgraphs in `gr-ccsds/USLP/GNURadioFiles/Files/`. The TX defaults are the HackRF minimum, for open-air tests. If the board does not hear the ground, raise `--tx-if-gain` first.

## Open-air rules

These notes assume a US amateur license (47 CFR Part 97). The licensee must confirm them before the first open-air test.

- A licensed control operator must be present whenever the HackRF or the board transmits.
- Give the radio your callsign: `make radio CALLSIGN=<your callsign>`. The radio then sends the callsign in Morse code when it starts, at least every 9 minutes while it transmits, and when you stop it with Ctrl-C. Part 97 requires an ID at least every 10 minutes and at the end of each communication. Each Morse ID takes about 4 s at 20 words per minute, so a PUSP reply can be missed during it. PUSP sends again.
- The board also transmits: its beacon goes out about once a minute with no ground command. On the ground, the board is not a space station, so it must identify too. The callsigns in its packets (`BSEBSE`, and `bsegnd` that it expects from the ground) are placeholders. See `gr-ccsds/report.md`.
- The HackRF TX power is at its minimum by default. The RF amplifier is off and the TX VGA is at 0 dB (`pvdx_trx.py --tx-gain 0 --tx-if-gain 0`). The board's AT86RF215 is also at its minimum, `UHF_TX_POWER 0`, about -17 dBm at the chip, in `PVDXosV2/src/tasks/uhf_radio/uhf_radio_task.h`. Neither value is measured yet.
- Put a 70 cm bandpass filter between the HackRF and the antenna. The HackRF has no output filter for its harmonics.
- The signal is 50 kbaud and about 51 kHz wide (99% power), inside the 70 cm limits of 56 kbaud and 100 kHz.

## Known limits

These are untested until the first radio test:

- The radio script closes RX and opens TX for each batch. The switch time is not measured yet. PUSP re-sends every second, five times, so a slow switch will likely still work.
- The flight CFDP `MAX_FILE_SIZE` is 4096 octets (a placeholder). An uplink with a display bitmap (`pvdx_ground --display`) is larger.
- The callsigns are still placeholders, and three of them disagree. See `gr-ccsds/report.md`.

## Soak test

`soak/` runs the flatsat for days with no resets: a simulated orbit through the flatsat-hil tester, monitors on
everything the flatsat logs, and a ground pass over the HackRF in each pass window (`pvdx_trx.py` and `pvdx_ground`).
See `soak/README.md`.

```bash
make soak-test                  # offline: the monitors, and the ground station against a simulated satellite
make soak SOAK_ARGS="--hours 24"
```

## Update the submodules

To move both submodules to the newest commit of their branches, run:

```bash
git submodule update --remote --recursive
git add gr-ccsds PVDXosV2 flatsat-hil
git commit -m "Update the submodules"
```

Then run `make test` again. If a flight wire format changed, the flight-vector test fails.
