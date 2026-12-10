# PVDX comms test: the ground stack (gr-ccsds) against the flight OS (PVDXosV2).
# See README.md. Run these from this folder.
#
#   make                 build the ground stack (gr-ccsds/stack)
#   make test            all ground tests: CFDP, SPP, flight vectors, offline runthrough
#   make radio-test      GNU Radio loopback of the radio script (no hardware)
#   make radio           start the HackRF radio script (leave it running). CALLSIGN=<call> sends a CW ID
#   make ground          full test against the board: link, uplink, image (start make radio first)
#   make downlink-test   receive only: wait for a satellite beacon (start make radio first)
#   make uplink-test     transmit only: send SYN bursts, check the satellite log (start make radio first)
#   make soak            start the flatsat soak test (soak/README.md); SOAK_ARGS="--hours 24" etc. go to soak/run.py
#   make soak-test       the soak's offline tests: monitors, and the ground station against a simulated satellite
#   make flight          build the flight image (needs the ARM toolchain, see PVDXosV2/README.md)
#   make clean

GR := gr-ccsds
FLIGHT_OS := PVDXosV2
# The flight sources the flight-vector test compiles on the host
FLIGHT := $(CURDIR)/$(FLIGHT_OS)/src
PHOTOS ?= 1
# Station callsign, sent in Morse when the radio starts, every 9 minutes while it transmits, and when it stops
CALLSIGN ?=

# The Python with flatsat-hil/hil/requirements.txt installed (pytest, pylink-square, numpy)
PYTHON ?= python3
SOAK_ARGS ?=

.PHONY: all test radio-test radio ground downlink-test uplink-test soak soak-test flight clean submodules

all: submodules
	$(MAKE) -C $(GR)/stack FLIGHT=$(FLIGHT)

test: all
	$(MAKE) -C $(GR)/cfdp test
	$(MAKE) -C $(GR)/spp test
	$(MAKE) -C $(GR)/stack test FLIGHT=$(FLIGHT)

radio-test: submodules
	$(MAKE) -C $(GR)/stack radio-test

radio: submodules
	python3 $(GR)/USLP/GNURadioFiles/pvdx_trx.py $(if $(CALLSIGN),--callsign $(CALLSIGN))

ground: all
	cd $(GR)/stack && ./bin/pvdx_ground --photos $(PHOTOS) --out $(CURDIR)/ground_out

downlink-test: all
	cd $(GR)/stack && ./bin/pvdx_ground --mode downlink --out $(CURDIR)/ground_out

uplink-test: all
	cd $(GR)/stack && ./bin/pvdx_ground --mode uplink --out $(CURDIR)/ground_out

soak: all
	@test -f flatsat-hil/hil/lib/tester.py || { echo "flatsat-hil missing. Run: git submodule update --init"; exit 1; }
	cd soak && PYTHON=$(PYTHON) ./start.sh $(SOAK_ARGS)

soak-test: all
	$(MAKE) -C $(GR)/stack cli-test
	$(PYTHON) -m pytest -q soak/tests

flight: submodules
	$(MAKE) -C $(FLIGHT_OS)

clean:
	-$(MAKE) -C $(GR)/stack clean
	-$(MAKE) -C $(GR)/cfdp clean
	-$(MAKE) -C $(GR)/spp clean
	-$(MAKE) -C $(GR)/USLP clean

submodules:
	@test -f $(GR)/stack/Makefile && test -f $(FLIGHT_OS)/src/ccsds/uslp.c || \
	  { echo "Submodules missing. Run: git submodule update --init --recursive"; exit 1; }
