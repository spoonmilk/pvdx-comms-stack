# PVDX comms test

This repository runs the full PVDX communications test: the ground station against the satellite. It pins the two repositories involved as git submodules:

| Folder | Repository | Branch | Contents |
|---|---|---|---|
| `gr-ccsds/` | `BrownSpaceEngineering/gr-ccsds` | `pvdx-comms-stack` | Ground stack: CFDP, SPP, USLP, PUSP, the `pvdx_ground` program, and the HackRF radio script |
| `PVDXosV2/` | `BrownSpaceEngineering/PVDXosV2` | `radio-task` | Flight OS: the satellite side, and the source of truth for every wire format |

The design, the mismatches found between the two sides, and the open items are in `gr-ccsds/report.md`.

## Get the code

Clone with the submodules:

```bash
git clone --recurse-submodules <url of this repository>
cd pvdx-comms-test
```

If you cloned without `--recurse-submodules`, run `git submodule update --init --recursive`.

The submodule URLs use SSH (`git@github.com:...`). You need a GitHub SSH key with access to the BrownSpaceEngineering organization.

## Requirements

Ground side, on Linux:

- `g++` with C++20 (tested with GCC 16), `gcc`, `make`, `python3`
- GNU Radio 3.10 with gr-osmosdr, and `numpy`, for the radio script
- `hackrf` tools and one HackRF One, for the radio test

Flight side:

- The ARM toolchain, SEGGER J-Link tools, and a PVDX board. Follow "Toolchain Installation" in `PVDXosV2/README.md`.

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
2. Start the radio and leave it running: `make radio`.
3. In another terminal, run the ground station: `make ground`.

The ground station does these steps:

1. It opens the link with PUSP (SYN, SYN_ACK, SRT).
2. It uplinks a command file with SET_UNIX_TIME and SEND_PHOTO 1, with CFDP Class 2 on VC 4.
3. It waits for the downlinked image.

The ground station writes the image and its logs to `ground_out/`. To ask for more images, run `make ground PHOTOS=3`. To see every option, run `gr-ccsds/stack/bin/pvdx_ground --help`.

### What success looks like

- The ground station prints `uplink of N octets acknowledged`, then `photo 1 written to ground_out/...`.
- The satellite log shows the received uplink and its commands, then the CFDP put of the image.

If the satellite does not answer SYN, check these first:

- The frequency: both sides use 437.765 MHz. To change the radio's frequency, run `python3 gr-ccsds/USLP/GNURadioFiles/pvdx_trx.py --freq <Hz>`.
- The radio script's terminal: each batch of bursts prints a "sent" line.
- The gains in `pvdx_trx.py --help`. The defaults come from the working flowgraphs in `gr-ccsds/USLP/GNURadioFiles/Files/`.

## Known limits

These are untested until the first radio test:

- The radio script closes RX and opens TX for each batch. The switch time is not measured yet. PUSP re-sends every second, five times, so a slow switch will likely still work.
- The flight CFDP `MAX_FILE_SIZE` is 4096 octets (a placeholder). An uplink with a display bitmap (`pvdx_ground --display`) is larger.
- The callsigns are still placeholders, and three of them disagree. See `gr-ccsds/report.md`.

## Update the submodules

To move both submodules to the newest commit of their branches, run:

```bash
git submodule update --remote --recursive
git add gr-ccsds PVDXosV2
git commit -m "Update gr-ccsds and PVDXosV2"
```

Then run `make test` again. If a flight wire format changed, the flight-vector test fails.
