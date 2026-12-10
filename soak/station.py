"""The soak's ground station: pvdx_trx.py on the HackRF and pvdx_ground (gr-ccsds/stack), driven as programs.

    GroundStation
      |- keeps the radio process running: pvdx_trx.py (or, in tests, sat_sim), restarted if it exits or the HackRF
      |  drops off USB
      |- between passes: pvdx_ground --mode listen, every beacon to beacons.jsonl -> telemetry.decode() -> monitors
      '- in each pass window: pvdx_ground --uplink-file <uplinks.plan()'s file> --receive N --pass-s <window left>
                              --json pass.json -> a pass report -> monitors

Only one pvdx_ground runs at a time (the capture port has one listener), so the listener stops for each pass. The
satellite sends no beacons while a link is open, so nothing is missed.

It gives the monitors (soak/monitors.py) what the old flatsat-hil ground station did, through runner.post(): every
beacon to RadioLink.on_frame() and the telemetry monitors, every pass to RadioLink.on_pass() and Uplinks.on_pass().
pvdx_ground doesn't measure signal power, frequency offset or FEC, so those stay empty. It doesn't report the beacon's
VC frame count either: a burst is a group of beacons less than a burst gap apart, and a burst's count goes up by the
number of beacon periods since the last one, so a missed burst still shows as a step of more than one.

Run directory files: beacons.jsonl (pvdx_ground's raw beacon lines), telemetry.jsonl (decoded), frames.jsonl (one line
per beacon, as before), passes.jsonl (one line per pass), passes/<n>/ (that pass's uplink file, pass.json, pvdx_ground's
output and log, and the files received), listen/ (the listener's logs) and trx.log (the radio process).
"""

import json
import os
import re
import shlex
import signal
import subprocess
import threading
import time
from types import SimpleNamespace

import report
import uplinks

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, ".."))
DEFAULT_GROUND = os.path.join(REPO, "gr-ccsds", "stack", "bin", "pvdx_ground")
DEFAULT_TRX = os.path.join(REPO, "gr-ccsds", "USLP", "GNURadioFiles", "pvdx_trx.py")
STATION_CALLSIGN = "AC1VL"  # Every transmission identifies as this station (pvdx_trx.py refuses frames without it)

# pvdx_trx.py lost the HackRF (it happens when the flatsat is power-cycled)
TRX_FAILED = re.compile(r"Failed to stop RX streaming|hackrf_\w+\(\) failed|HACKRF_ERROR|No HackRF")
PUSP_SYN, PUSP_SWC = 1, 6


def resolve(path):
    """A config path, relative to the repository root."""
    return path if os.path.isabs(path) else os.path.normpath(os.path.join(REPO, path))


def trx_command(r):
    """The radio process from [radio]: pvdx_trx.py with the cable settings, or trx_command as given."""
    if r.get("trx_command"):
        return [resolve(r["trx_command"][0]) if os.sep in r["trx_command"][0] else r["trx_command"][0],
                *r["trx_command"][1:]]
    callsign = r.get("callsign", STATION_CALLSIGN)
    if callsign.upper() != STATION_CALLSIGN:
        raise ValueError(f"[radio] callsign is {callsign!r}: every transmission must identify as {STATION_CALLSIGN}")
    return [r.get("trx_python", "python3"), "-u", DEFAULT_TRX, "--callsign", STATION_CALLSIGN,
            "--tx-samp-rate", str(r.get("tx_samp_rate", 8e6)), "--tx-if-gain", str(r.get("tx_if_gain", 20)), "--timing"]


def files_expected(plan):
    """Files the satellite sends back for this pass's commands (if it has them)."""
    n = 0
    for cmd in plan["commands"]:
        if cmd["name"] == "SEND_PHOTO":
            n += max(int(cmd.get("value", 1)), 0)
        elif cmd["name"] == "SEND_IV_CURVE":
            n += 1
    return n


class Beacons:
    """Turns pvdx_ground's beacon lines into what RadioLink.on_frame() reads: a frame with a VC frame count that goes up
    once per burst (by the beacon periods since the last burst)."""

    def __init__(self, beacon_period_s, burst_s, vcid):
        self.period = beacon_period_s
        self.gap = burst_s + 5  # Beacons further apart than this are separate bursts
        self.vcid = vcid
        self.count = 0
        self.last_t = None
        self.burst_t = None
        self.after_pass = False

    def pass_happened(self):
        """The satellite sends no beacons during a pass and until its link times out: the next burst is the next one,
        whatever the gap."""
        self.after_pass = True

    def frame(self, t, data, sat_time, boot_time):
        if self.last_t is None:
            self.burst_t = t
        elif t - self.last_t > self.gap:
            step = 1 if self.after_pass else max(1, round((t - self.burst_t) / self.period))
            self.count = (self.count + step) % 256
            self.burst_t = t
            self.after_pass = False
        self.last_t = t
        f = SimpleNamespace(vcid=self.vcid, vc_frame_count=self.count, apid=None, sequence_count=None, data=data,
                            timestamp=sat_time, boot_timestamp=boot_time)
        return SimpleNamespace(t=t, frame=f, error="", fcs_ok=True, coded=False, power_db=None, freq_offset_hz=None,
                               fec="", corrected_bits=None, coded_bits=None)


class GroundStation(threading.Thread):
    def __init__(self, runner, config, passes):
        super().__init__(daemon=True)
        import ccsds

        self.runner = runner
        self.config = config
        self.passes = passes
        r = config["radio"]
        self.r = r
        self.ground = resolve(r.get("ground", DEFAULT_GROUND))
        if not os.access(self.ground, os.X_OK):
            raise FileNotFoundError(f"{self.ground} isn't built: run make in the repository root")
        self.trx_cmd = trx_command(r)
        self.trx_env = dict(os.environ)
        if r.get("trx_pythonpath"):
            self.trx_env["PYTHONPATH"] = r["trx_pythonpath"] + os.pathsep + self.trx_env.get("PYTHONPATH", "")
        self.restart_after_s = r.get("restart_after_s", 30)
        self.trx_ready = re.compile(r.get("trx_ready", r"RX first samples|simulated satellite"))
        c = ccsds.constants()
        self.beacons = Beacons((c["UHF_BEACON_PERIOD_MS"] + c["UHF_BEACON_BURST_MS"]) / 1000,
                               c["UHF_BEACON_BURST_MS"] / 1000, c.get("RADIO_STREAM_TELEMETRY", 2))
        d = runner.run_dir
        self.beacons_path = os.path.join(d, "beacons.jsonl")
        self.telemetry_log = open(os.path.join(d, "telemetry.jsonl"), "a", buffering=1)
        self.frames = open(os.path.join(d, "frames.jsonl"), "a", buffering=1)
        self.pass_log = os.path.join(d, "passes.jsonl")
        self.trx_log_path = os.path.join(d, "trx.log")
        self.trx = None
        self.trx_log = None
        self.trx_started = 0.0
        self.trx_down_since = None
        self.listener = None
        self.beacon_offset = os.path.getsize(self.beacons_path) if os.path.exists(self.beacons_path) else 0
        self.lock = threading.Lock()

    # ---------- The radio process ----------

    def _event(self, severity, message, lines=None):
        import monitors

        t = time.time()
        self.runner.post(lambda: self.runner.emit(monitors.Event(t, severity, "radio", message, lines or [])))

    def _trx_alive(self):
        return self.trx is not None and self.trx.poll() is None

    def _trx_failed_text(self, start):
        """A HackRF failure line in trx.log since offset start, or None."""
        try:
            with open(self.trx_log_path, errors="replace") as f:
                f.seek(start)
                for line in f:
                    if TRX_FAILED.search(line):
                        return line.strip()
        except OSError:
            pass
        return None

    def start_trx(self):
        """Starts the radio process and waits for it to receive. Returns whether it did."""
        self.trx_log = open(self.trx_log_path, "a", buffering=1)
        self.trx_log.write(f"==== {report.iso(time.time())} {shlex.join(self.trx_cmd)}\n")
        self.trx_log_start = self.trx_log.tell()
        self.trx = subprocess.Popen(self.trx_cmd, stdout=self.trx_log, stderr=subprocess.STDOUT, env=self.trx_env,
                                    start_new_session=True)
        self.trx_started = time.time()
        deadline = time.time() + 60
        while time.time() < deadline and not self.runner.stop.is_set():
            if not self._trx_alive():
                break
            with open(self.trx_log_path, errors="replace") as f:
                f.seek(self.trx_log_start)
                if self.trx_ready.search(f.read()):
                    self.trx_down_since = None
                    return True
            time.sleep(0.5)
        self._event("warn", f"the radio process didn't start receiving (see {self.trx_log_path})")
        self.stop_trx()
        return False

    def stop_trx(self):
        if self.trx is not None:
            if self.trx.poll() is None:
                os.killpg(self.trx.pid, signal.SIGINT)  # pvdx_trx.py sends its closing CW ID on SIGINT
                try:
                    self.trx.wait(30)
                except subprocess.TimeoutExpired:
                    os.killpg(self.trx.pid, signal.SIGKILL)
                    self.trx.wait()
            self.trx = None
        if self.trx_log is not None:
            self.trx_log.close()
            self.trx_log = None

    def check_trx(self):
        """Restarts the radio process if it exited or lost the HackRF, at most once per restart_after_s."""
        failure = None
        if self.trx is None:
            failure = "not running"
        elif not self._trx_alive():
            failure = f"exited with {self.trx.returncode}"
        else:
            failure = self._trx_failed_text(self.trx_log_start)
        if failure is None:
            return True
        if self.trx is not None:
            self._event("warn", f"radio process: {failure}; restarting it in {self.restart_after_s} s")
            self.stop_listener()
            self.stop_trx()
            self.trx_down_since = time.time()
        if self.trx_down_since is not None and time.time() - self.trx_down_since < self.restart_after_s:
            return False
        if self.start_trx():
            return True
        self.trx_down_since = time.time()
        return False

    # ---------- Listening between passes ----------

    def start_listener(self):
        out = os.path.join(self.runner.run_dir, "listen")
        os.makedirs(out, exist_ok=True)
        cmd = [self.ground, "--mode", "listen", "--out", out, "--beacons", self.beacons_path,
               "--json", os.path.join(out, "listen.json")]
        log = open(os.path.join(out, "pvdx_ground.out"), "a")
        self.listener = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=out)
        log.close()

    def stop_listener(self):
        if self.listener is not None:
            if self.listener.poll() is None:
                self.listener.terminate()
                try:
                    self.listener.wait(15)
                except subprocess.TimeoutExpired:
                    self.listener.kill()
                    self.listener.wait()
            self.listener = None
        self.read_beacons()

    def read_beacons(self):
        """Feeds the beacon lines pvdx_ground added since the last read to the monitors."""
        import telemetry

        if not os.path.exists(self.beacons_path):
            return
        with open(self.beacons_path, "rb") as f:
            f.seek(self.beacon_offset)
            chunk = f.read()
        end = chunk.rfind(b"\n") + 1  # A line still being written waits for the next read
        self.beacon_offset += end
        for raw in chunk[:end].splitlines():
            try:
                b = json.loads(raw)
                data = bytes.fromhex(b["hex"])
            except (ValueError, KeyError):
                continue
            t = b["t"]
            rx = self.beacons.frame(t, data, b.get("sat_time"), b.get("boot_time"))
            record = {"time": report.iso(t), "dir": "down", "beacon": True, "error": "", "vc": rx.frame.vcid,
                      "count": rx.frame.vc_frame_count, "len": len(data), "sat_time": b.get("sat_time")}
            tel = None
            try:
                tel = telemetry.decode(data, b.get("sat_time"), b.get("boot_time"))
                record["telemetry"] = telemetry.summary(tel)
                self.telemetry_log.write(json.dumps({"time": report.iso(t), **tel}) + "\n")
            except ValueError as e:
                record["error"] = f"telemetry: {e}"
                rx.error = record["error"]
            self.frames.write(json.dumps(record) + "\n")
            self.runner.post(lambda rx=rx: self.runner.radio.on_frame(rx.t, rx, True))
            if tel is not None:
                self.runner.post(lambda t=t, tel=tel: self.runner.on_telemetry(t, tel))

    # ---------- Passes ----------

    def run_one_pass(self, number, duration_s):
        now = time.time()
        plan = uplinks.plan(self.config, number, now)
        out = os.path.join(self.runner.run_dir, "passes", str(number))
        os.makedirs(out, exist_ok=True)
        uplink_path = os.path.join(out, "uplink.bin")
        with open(uplink_path, "wb") as f:
            f.write(plan["data"])
        expected = files_expected(plan)
        json_path = os.path.join(out, "pass.json")
        seq = int(now)
        cmd = [self.ground, "--uplink-file", uplink_path, "--receive", str(expected), "--seq", str(seq),
               "--pass-s", str(max(int(duration_s), 30)), "--timeout", str(max(int(duration_s), 30)),
               "--out", out, "--json", json_path]
        self.runner.post(lambda t=now, d=duration_s: self.runner.radio.pass_started(t, d))
        self.beacons.pass_happened()
        with open(os.path.join(out, "pvdx_ground.out"), "w") as log:
            proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=out)
            while proc.poll() is None:
                if self.runner.stop.wait(0.5):
                    proc.terminate()  # pvdx_ground still writes its JSON
            proc.wait()
        result = self.pass_report(now, json_path, os.path.join(out, "pvdx_ground.out"), plan, expected)
        end = time.time()
        record = {"time": report.iso(now), "established": result.established, "establish_s": result.establish_s,
                  "turns_given": result.turns_given, "turns_taken": result.turns_taken, "sent": result.sent,
                  "resent": result.resent, "received": len(result.received), "failure": result.failure,
                  "step": plan["step"], "commands": plan["commands"], "files_expected": expected,
                  "files": result.files, "exit": proc.returncode}
        if result.uplink is not None:
            u = result.uplink
            record["uplink"] = {"seq": u.seq, "bytes": len(plan["data"]), "succeeded": u.succeeded,
                                "finished": u.finished, "delivery": u.delivery, "turns": u.turns,
                                "resent_pdus": u.resent_pdus}
        with open(self.pass_log, "a") as f:
            f.write(json.dumps(record) + "\n")

        p = self.passes
        next_pass = p.start + p.offset_s + (p.number(now) + 1) * p.interval_s
        self.runner.post(lambda r=result: self.runner.radio.on_pass(end, r))
        delivered = result.uplink is not None and result.uplink.succeeded
        if delivered and plan["transmit_off"]:
            self.runner.post(lambda: self.runner.radio.expect_silence(next_pass))
        if delivered and plan["reboot"] and self.runner.resets is not None:
            link_timeout_s = self.runner.radio.link_timeout_s  # The satellite reboots once its link times out
            self.runner.post(lambda: self.runner.resets.expect_reboot(end + link_timeout_s))
        if self.runner.uplinks is not None:
            self.runner.post(lambda r=result: self.runner.uplinks.on_pass(end, r, plan, next_pass=next_pass))
        got = sum(1 for f in result.files if f["status"] == "OK")
        if expected and got < expected and result.uplink is not None and result.uplink.succeeded:
            self._event("info", f"pass {number}: {got} of {expected} files received (the satellite may have none to "
                                f"send: see the uplink check)")
        return result

    @staticmethod
    def pass_report(start, json_path, output_path, plan, expected):
        """pvdx_ground's pass.json as the pass report the monitors read (flatsat-hil ground.PassReport's fields)."""
        try:
            with open(json_path) as f:
                j = json.load(f)
        except (OSError, ValueError) as e:
            j = {"error": f"no result from pvdx_ground ({e})", "link": {}, "uplink": {}, "received": [], "stats": {},
                 "pusp_sent": []}
        link, up, stats = j.get("link", {}), j.get("uplink", {}), j.get("stats", {})
        sent = j.get("pusp_sent", [])
        syn = sent[PUSP_SYN] if len(sent) > PUSP_SYN else 0
        swc = sent[PUSP_SWC] if len(sent) > PUSP_SWC else 0
        try:
            with open(output_path, errors="replace") as f:
                lines = [line.rstrip() for line in f if line.startswith(("[SENDER2]", "[ground]"))]
        except OSError:
            lines = []
        uplink = None
        if up.get("tried"):
            finished = bool(up.get("finished_received"))
            uplink = SimpleNamespace(
                seq=j.get("seq"), succeeded=bool(up.get("done")) and up.get("status") == "OK" and finished,
                finished=finished, delivery=up.get("delivery", ""),
                delivery_incomplete=up.get("delivery") == "incomplete", done_t=up.get("done_unix") or None,
                turns=stats.get("turns_taken", 0),
                resent_pdus=stats.get("naks_in", 0), events=lines[-40:])
        failure = ""
        if not link.get("established"):
            failure = j.get("error") or "no link"
        elif uplink is None or not uplink.succeeded:
            failure = j.get("error") or "uplink not finished"
        files = [{"path": f.get("path", ""), "octets": f.get("octets", 0), "status": f.get("status", "")}
                 for f in j.get("received", [])]
        return SimpleNamespace(
            start=start, established=bool(link.get("established")), establish_s=link.get("seconds"),
            turns_given=swc, turns_taken=stats.get("turns_taken", 0), sent=stats.get("bursts_sent", 0),
            resent=max(syn - 1, 0) + stats.get("naks_in", 0), received=[f for f in files if f["status"] == "OK"],
            failure=failure, uplink=uplink, files=files, stats=stats)

    # ---------- The thread ----------

    def run(self):
        done = set()
        p = self.passes
        try:
            while not self.runner.stop.is_set():
                if not self.check_trx():
                    self.runner.stop.wait(1.0)
                    continue
                now = time.time()
                if p.in_pass(now) and p.number(now) not in done:
                    done.add(p.number(now))
                    remaining = p.pass_s - ((now - p.start - p.offset_s) % p.interval_s)
                    self.stop_listener()
                    self.run_one_pass(p.number(now), remaining)
                    continue
                if self.listener is None or self.listener.poll() is not None:
                    self.start_listener()
                self.read_beacons()
                self.runner.stop.wait(0.5)
        except Exception as e:  # Reported, and the runner carries on without a ground station
            self._event("fail", f"ground station stopped: {type(e).__name__}: {e}")
            raise
        finally:
            self.stop_listener()
            self.stop_trx()

    def close(self):
        self.stop_listener()
        self.stop_trx()
        for f in (self.telemetry_log, self.frames):
            f.close()
