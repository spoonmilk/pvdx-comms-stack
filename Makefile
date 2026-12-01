# PVDX comms test: the ground stack (gr-ccsds) against the flight OS (PVDXosV2).
# See README.md. Run these from this folder.
#
#   make              build the ground stack (gr-ccsds/stack)
#   make test         all ground tests: CFDP, SPP, flight vectors, offline runthrough
#   make radio-test   GNU Radio loopback of the radio script (no hardware)
#   make radio        start the HackRF radio script (leave it running)
#   make ground       run the ground station against the board (start make radio first)
#   make flight       build the flight image (needs the ARM toolchain, see PVDXosV2/README.md)
#   make clean

GR := gr-ccsds
FLIGHT_OS := PVDXosV2
# The flight sources the flight-vector test compiles on the host
FLIGHT := $(CURDIR)/$(FLIGHT_OS)/src
PHOTOS ?= 1

.PHONY: all test radio-test radio ground flight clean submodules

all: submodules
	$(MAKE) -C $(GR)/stack FLIGHT=$(FLIGHT)

test: all
	$(MAKE) -C $(GR)/cfdp test
	$(MAKE) -C $(GR)/spp test
	$(MAKE) -C $(GR)/stack test FLIGHT=$(FLIGHT)

radio-test: submodules
	$(MAKE) -C $(GR)/stack radio-test

radio: submodules
	python3 $(GR)/USLP/GNURadioFiles/pvdx_trx.py

ground: all
	cd $(GR)/stack && ./bin/pvdx_ground --photos $(PHOTOS) --out $(CURDIR)/ground_out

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
