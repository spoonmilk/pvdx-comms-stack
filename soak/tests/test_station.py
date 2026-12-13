"""The ground station (soak/station.py) end to end with no radio hardware: the real runner and monitors, pvdx_ground,
and gr-ccsds's sat_sim (a simulated satellite on pvdx_trx.py's UDP ports) as the radio process. sat_sim sends beacons
serialized by PVDXos's own telemetry code, answers the uplinks and sends files back. Takes about a minute.

Needs gr-ccsds/stack built (make in the repository root) and UDP ports 5000 and 5001 free (no pvdx_trx.py running).
"""

import ctypes
import json
import os
import socket
import types
import sys
import time

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(REPO, "flatsat-hil", "hil", "lib"))
os.environ.setdefault("PVDX_ROOT", os.path.join(REPO, "PVDXosV2"))

import tomllib  # noqa: E402

import ccsds  # noqa: E402
import run  # noqa: E402
import monitors  # noqa: E402
import schedule  # noqa: E402
import station  # noqa: E402
import uplinks  # noqa: E402
import telemetry  # noqa: E402

SAT_SIM = os.path.join(REPO, "gr-ccsds", "stack", "bin", "sat_sim")


def ports_free():
    for port in (5000, 5001):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
        finally:
            s.close()
    return True


def telemetry_sample():
    """A beacon payload from PVDXos's serializer (ground_api.c's ground_telemetry_sample())."""
    c = ccsds.constants()
    buf = ctypes.create_string_buffer(c["TELEMETRY_DOWNLINK_SIZE"])
    assert ccsds.library().ground_telemetry_sample(buf, len(buf)) == 0
    return buf.raw


def test_trx_command_is_pvdx_trx_with_the_station_callsign():
    cmd = station.trx_command({"tx_if_gain": 20})
    assert cmd[2].endswith("pvdx_trx.py") and cmd[cmd.index("--callsign") + 1] == "AC1VL"
    assert cmd[cmd.index("--tx-if-gain") + 1] == "20"
    with pytest.raises(ValueError):
        station.trx_command({"callsign": "N0CALL"})


def test_beacon_bursts_count_like_vc_frame_counts():
    b = station.Beacons(beacon_period_s=70, burst_s=10, vcid=2)
    counts = [b.frame(t, b"", 0, 0).frame.vc_frame_count for t in (0, 1, 2, 70, 71, 210)]
    # A burst keeps its count; the next burst is one more; a burst two periods later (one missed) is two more
    assert counts == [0, 0, 0, 1, 1, 3]
    b.pass_happened()  # A pass and the link timeout: a long gap, but no burst missed
    assert b.frame(500, b"", 0, 0).frame.vc_frame_count == 4


def test_pass_report_from_pvdx_ground_json(tmp_path):
    j = {"seq": 7, "error": "", "link": {"tried": True, "established": True, "seconds": 1.5, "attempts": 1},
         "uplink": {"tried": True, "done": True, "status": "OK", "finished_received": True, "delivery": "incomplete"},
         "received": [{"path": "x.bin", "octets": 10, "done": True, "status": "OK"}],
         "stats": {"turns_taken": 3, "naks_in": 1, "bursts_sent": 12}, "pusp_sent": [0, 2, 0, 1, 0, 0, 4, 0]}
    path = tmp_path / "pass.json"
    path.write_text(json.dumps(j))
    r = station.GroundStation.pass_report(0.0, str(path), str(tmp_path / "none.out"), {"commands": []}, 1)
    assert r.established and r.failure == "" and r.uplink.succeeded and r.uplink.delivery_incomplete
    assert (r.turns_given, r.turns_taken, r.resent, len(r.received)) == (4, 3, 2, 1)
    path.write_text(json.dumps({**j, "link": {"established": False}, "error": "no SYN_ACK"}))
    r = station.GroundStation.pass_report(0.0, str(path), str(tmp_path / "none.out"), {"commands": []}, 1)
    assert not r.established and r.failure == "no SYN_ACK"
    r = station.GroundStation.pass_report(0.0, str(tmp_path / "missing.json"), "", {"commands": []}, 0)
    assert not r.established and "no result" in r.failure


@pytest.mark.skipif(not os.access(SAT_SIM, os.X_OK), reason="gr-ccsds/stack isn't built (make)")
def test_station_listens_and_runs_passes_against_the_simulated_satellite(tmp_path):
    if not ports_free():
        pytest.skip("UDP 5000/5001 in use (pvdx_trx.py running?)")
    with open(os.path.join(HERE, "..", "multiday_soak.toml"), "rb") as f:
        config = tomllib.load(f)
    beacon = telemetry_sample()
    config["radio"].update(enabled=True, restart_after_s=2, trx_command=[
        SAT_SIM, "--beacon-s", "2", "--beacon-frames", "2", "--beacon-hex", beacon.hex(), "--loss", "0.02",
        "--out", str(tmp_path / "sat")])
    config["radio"]["commands"]["rotation"] = ["send_photo", "send_iv_curve"]
    config["passes"].update(interval_s=25, pass_s=20, offset_s=6)
    start = time.time()
    runner = run.Runner(config, str(tmp_path), {"id": "test", "start": start, "config": "test"}, echo=False,
                        radio_constants=ccsds.constants())
    _, passes = schedule.from_config(config, start)
    gs = station.GroundStation(runner, config, passes)
    gs.start()
    try:
        end = start + 48  # Two passes (windows at 6-26 s and 31-51 s; each takes a few s), listening around them
        while time.time() < end:
            runner.tick(time.time())
            time.sleep(0.25)
    finally:
        runner.stop.set()
        gs.join(timeout=60)
        gs.close()
    runner.drain()

    records = [json.loads(line) for line in open(tmp_path / "passes.jsonl")]
    assert [r["step"] for r in records] == ["send_photo", "send_iv_curve"], records
    for r in records:
        assert r["established"] and r["failure"] == "", r
        assert r["uplink"]["succeeded"] and r["uplink"]["delivery"] == "complete", r
        assert r["files_expected"] == 1 and [f["status"] for f in r["files"]] == ["OK"], r
    assert records[0]["files"][0]["octets"] == 20000 and records[1]["files"][0]["octets"] == 600

    tel = [json.loads(line) for line in open(tmp_path / "telemetry.jsonl")]
    assert len(tel) >= 4
    assert tel[0]["eps.voltage"][3] == telemetry.decode(beacon)["eps.voltage"][3]
    assert tel[0]["timestamp"] > 1_700_000_000  # From the packet header (radio-task's telemetry has none of its own)
    assert runner.radio.passes == 2 and runner.radio.passes_failed == 0
    assert runner.radio.beacons == len(tel)
    assert runner.uplinks.sent == 2 and runner.uplinks.failed == 0
    radio_fails = [e for e in runner.events.all() if e["severity"] == "fail" and e["monitor"] == "radio"]
    assert radio_fails == []
    assert gs.trx is None and gs.listener is None  # Both processes stopped


def _uplink_monitor(config):
    events = []
    m = next(m for m in monitors.build(config, events.append, ccsds.constants()) if m.name == "uplink")
    return m, events


def _report(start, done_t):
    u = types.SimpleNamespace(seq=1, succeeded=True, events=[], turns=3, resent_pdus=0, delivery_incomplete=False,
                              done_t=done_t)
    return types.SimpleNamespace(start=start, uplink=u, failure="")


def test_a_check_met_during_the_pass_counts():
    """SEND_PHOTO queues its file as soon as the file arrives, before the pass ends and its checks exist."""
    with open(os.path.join(HERE, "..", "multiday_soak.toml"), "rb") as f:
        config = tomllib.load(f)
    config["radio"]["commands"]["rotation"] = ["send_photo"]
    m, events = _uplink_monitor(config)
    t0 = 1_800_000_000.0
    plan = uplinks.plan(config, 0, t0)
    m.on_line(t0 + 30, "[INFO|uplink_commands.c:59]: uplink: queued put of file 0 (index 0), 26569 bytes")
    m.on_pass(t0 + 120, _report(t0, t0 + 35), plan)
    assert any("photo queued" in e.message and e.severity == "info" for e in events), events
    assert not any("photo queued" in c["label"] for c in m.pending)


def test_the_clock_check_allows_for_the_uplink_time():
    """The satellite sets its clock to SET_UNIX_TIME's value when the file arrives: behind by the uplink's time."""
    with open(os.path.join(HERE, "..", "multiday_soak.toml"), "rb") as f:
        config = tomllib.load(f)
    config["radio"]["commands"]["rotation"] = []
    c = ccsds.constants()
    m, events = _uplink_monitor(config)
    t0 = 1_800_000_000.0
    plan = uplinks.plan(config, 0, t0)
    m.on_pass(t0 + 60, _report(t0, t0 + 38), plan)
    t = t0 + 150
    tel = {"timestamp": int(t - 38), "adcs.flags": c["TEL_ADCS_FLAG_UTC_VALID"], "command_timestamps": [0] * 16}
    m.on_telemetry(t, tel)
    assert any("UTC set" in e.message and e.severity == "info" for e in events), events
