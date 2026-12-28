"""Virtual test rig: shows the Smart Water system working without the hardware.

    ./.venv/bin/python demo.py        then open http://localhost:5070/duzenek

What is real and what is simulated:
  real       the project team's server code, an unchanged copy in sunucu/
  proposed   two alarm rules in new_rules.py, not in the team's code yet; can be switched off on the page
  simulated  water, pump, sensors and the ESP32 board (physics of tools/simulate_esp32.py)

The virtual board sends its readings to POST /api/device/readings every 2 seconds, like the
real board, and obeys the pump commands of the server. Everything runs on this computer with
a temporary database. The online server is used only after the user connects the simulation to
their own website account on the page (siteye_bagla.py).
"""
import json
import logging
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
TEAM = HERE / "sunucu"
PORT = int(os.getenv("DEMO_PORT", "5070"))
BASE = f"http://localhost:{PORT}"
DT = 2.0
SITE = os.getenv("DEMO_SITE", "https://smart-water-conservation-system.onrender.com")
SITE_SERVER = os.getenv("DEMO_SITE_SERVER", "https://smart-water-backend-0581.onrender.com")
SITE_FILE = Path(os.getenv("DEMO_SITE_FILE", HERE / ".site_baglantisi.json"))
LEAK_ALERTS = {"BURST_HIGH_FLOW", "LEAK_DETECTED", "LEAK_SUSPECTED", "PRESSURE_DROP",
               "CONTINUOUS_FLOW", "NIGHT_FLOW"}
SITE_WAIT_S = float(os.environ.get("DEMO_SITE_WAIT", 20))   # see Board.wait_for_site

FAULTS = ("pressure", "scale", "pump")
TEST_RUNS, TEST_WORKERS = 6, 4

# Warnings on the 20x4 display, copied from the firmware (esp32/smart_water_node/display_text.h).
LCD_ALARMS = {
    "LEAK_DETECTED": "! LEAK", "LEAK_SUSPECTED": "! Possible leak", "TANK_LOW": "! Tank low",
    "PUMP_NO_PRESSURE": "! No pressure", "PUMP_NOT_STOPPED": "! Pump not stopped",
    "PUMP_LOCAL_STOP": "! Dry, pump stopped", "LOAD_CELL_FAULT": "! Scale not reading",
    "PRESSURE_SENSOR_FAULT": "! Pressure sensor", "TANK_LEVEL_MISMATCH": "! Tank level differs",
    "BURST_HIGH_FLOW": "! Very high flow", "PRESSURE_DROP": "! Pressure dropped", "LOW_PRESSURE": "! Low pressure",
    "CONTINUOUS_FLOW": "! Non-stop flow", "NIGHT_FLOW": "! Night flow"}

sys.dont_write_bytecode = True
sys.path[:0] = [str(TEAM), str(TEAM / "tools"), str(HERE)]
_tmp = tempfile.TemporaryDirectory(prefix="sanal_duzenek_", ignore_cleanup_errors=True)   # Windows: file still open at exit
os.environ.update(DATABASE_URL=f"sqlite:///{_tmp.name}/demo.sqlite", MAIL_ENABLED="false",
                  SECRET_KEY=secrets.token_hex(32), JWT_SECRET_KEY=secrets.token_hex(32),
                  JWT_EXPIRES_HOURS="8760")  # default 24 h: a demo left open longer could not start the pump

import simulate_esp32 as sim  # noqa: E402
from flask import jsonify, request  # noqa: E402
from flask_jwt_extended import create_access_token  # noqa: E402

import kpi_test  # noqa: E402
from kpi_test import RIG_SETTINGS  # noqa: E402
import new_rules  # noqa: E402
from siteye_bagla import SiteLink  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import Device, User  # noqa: E402
from app.services import leak_estimate  # noqa: E402


def new_rig():
    return sim.Rig(destination="container", load_cell=True)


def set_taps(rig, tap, leak):
    rig.tap_open, rig.k_tap = tap > 0, sim.K_TAP * tap
    rig.leak_open, rig.k_leak = leak > 0, sim.K_LEAK * leak


def as_board(body):
    """A reading of the simulator as our board sends it: scale tared with the empty bottle."""
    body["firmware"] = "virtual"
    if body["tank_weight_g"] is not None:
        body["tank_weight_g"] = max(0.0, round(body["tank_weight_g"] - sim.EMPTY_TANK_G, 1))
    return body


def calibration_readings(positions=(0, 0.5, 1)):
    """The leak calibration of the rig: tap closed, half open and open, leak tap closed."""
    rig, readings = new_rig(), []
    for tap in positions:
        set_taps(rig, tap, 0)
        for _ in range(20):
            rig.tank_l = sim.TANK_CAPACITY_L
            readings.append({**as_board(rig.step(DT)), "tap_volume_l": 0.0, "return_volume_l": 0.0})   # not consumption
    return readings


def site_calibration():
    """The same calibration for the website. The website is sent tap + return as the flow (see for_site), and with
    that the server's check of the calibration is close to its limit: the readings above failed it in one of three
    tries. So each reading is averaged over many, and the last position goes down to the pressure that the open tap
    and the open leak tap reach together (as much water as a tap 1.45 times as wide)."""
    runs = [calibration_readings((0, 0.5, 1, 1.45)) for _ in range(40)]
    names = ("pressure", "tap_flow_lpm", "return_flow_lpm")
    return [{**same[0], **{n: round(sum(b[n] for b in same) / len(same), 4) for n in names}} for same in zip(*runs)]


def calibrated_curve():
    return leak_estimate.fit_curve([
        leak_estimate.Sample(i * DT, b["pressure"], b["tap_flow_lpm"], b["return_flow_lpm"])
        for i, b in enumerate(calibration_readings())])


class KpiTest:
    """The automatic K1/K2 test: kpi_test.py in a few processes, away from the running demo."""

    def __init__(self):
        self.rows, self.running, self.failed = [], False, False

    def start(self):
        if self.running:
            return
        self.rows, self.running, self.failed = [], True, False
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        names = list(kpi_test.SCENARIOS)
        workers = [threading.Thread(target=self._worker, args=(names[i::TEST_WORKERS],), daemon=True)
                   for i in range(TEST_WORKERS)]
        for w in workers:
            w.start()
        for w in workers:
            w.join()
        self.failed = len(self.rows) != len(names) * TEST_RUNS * 2
        self.running = False

    def _worker(self, names):
        for rules in ("team", "new"):         # the same runs with the present and the proposed rules
            p = subprocess.Popen([sys.executable, str(HERE / "kpi_test.py"), "--jsonl", "--runs", str(TEST_RUNS),
                                  "--rules", rules, "--scenarios", ",".join(names)], stdout=subprocess.PIPE, text=True)
            for line in p.stdout:
                self.rows.append({**json.loads(line), "rules": rules})
            p.wait()

    def state(self):
        done = list(self.rows)
        rows, old = ([r for r in done if r["rules"] == x] for x in ("new", "team"))
        table = []
        for name, (label, *_rest) in kpi_test.SCENARIOS.items():
            group = [r for r in rows if r["scenario"] == name]
            delays = sorted(r["delay_s"] for r in group if r["delay_s"] is not None)
            before = [r for r in old if r["scenario"] == name]
            table.append({"scenario": name, "label": label, "runs": len(group),
                          "old_runs": len(before), "old_alerts": sum(r["alert"] for r in before),
                          "alerts": sum(r["alert"] for r in group), "stops": sum(r["pump_stopped"] for r in group),
                          "delay": delays[len(delays) // 2] if delays else None})
        return {"running": self.running, "failed": self.failed, "done": len(done),
                "total": len(kpi_test.SCENARIOS) * TEST_RUNS * 2, "score": kpi_test.score(rows),
                "old_score": kpi_test.score(old), "table": table}


def lcd_rows(reading, pump_on, findings, leak_lpm, stopped_by, online, turn):
    """The four rows of the board's display, like prepareDisplay() in the firmware."""
    if not reading:
        return ["Smart Water System", "Starting...", "", ""]
    alarm = None
    if stopped_by:
        alarm = "! Dry, pump stopped"
    elif not online:
        alarm = "! No server"
    elif findings:
        first = max(findings, key=lambda f: f["severity"] == "critical")
        alarm = LCD_ALARMS.get(first["type"], "! Warning")
        if first["type"] == "LEAK_DETECTED" and leak_lpm:
            alarm = f"! LEAK {leak_lpm:.1f} L/min"
    weight = reading["tank_weight_g"]
    status = f"{'Pump:ON' if pump_on else 'Pump:OFF':<12} WiFi:OK"
    return ["Pressure: no sensor" if reading.get("pressure_fault") else f"Pressure: {reading['pressure']:.2f} bar",
            f"Tap {reading['tap_flow_lpm']:4.1f} Return {reading['return_flow_lpm']:4.1f}",
            "Tank: no reading" if weight is None else f"Tank: {weight / 1000:.1f} L",
            alarm if alarm and turn % 3 else status]      # warning twice, then pump and WiFi once


class Board(threading.Thread):
    """The virtual ESP32 with the rig around it."""

    def __init__(self, device_id, key, token):
        super().__init__(daemon=True)
        self.device_id, self.key, self.token = device_id, key, token
        self.lock = threading.RLock()
        self.rig = new_rig()
        self.rig.pump_on = False
        self.tap = self.leak = 0.0
        self.container_l = 0.0
        self.reading, self.online = {}, False
        self.events, self.trials, self.trial, self.alarm = [], [], None, None
        self.faults = dict.fromkeys(FAULTS, False)
        self.notice = None             # last pump, tank or sensor alert of the server
        self.loss = None               # water lost by the current (or last) leak
        self.findings, self.leak_seen = [], None       # last answer of the server
        self.stopped_by, self.turn = None, 0           # for the display
        self.use_rules("new")
        self.site = SiteLink(SITE_SERVER, SITE_FILE, RIG_SETTINGS, site_calibration, self.site_command)
        self.held_since = None         # our own server has found a leak and waits for the website

    # -- calls to the team's backend, over HTTP like the real board and website
    def call(self, method, path, body=None, user=False):
        headers = {"Content-Type": "application/json"}
        headers.update({"Authorization": "Bearer " + self.token} if user else {"X-API-Key": self.key})
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read() or b"{}")

    def use_rules(self, rules):
        self.rules = rules
        new_rules.use(rules == "new")

    def event(self, kind, **values):
        self.events.append({"time": time.strftime("%H:%M:%S"), "kind": kind, **values})
        del self.events[:-40]

    # -- trials: one leak or one normal use of the tap, scored like K1 / K2
    def end_trial(self, alert=None):
        t, self.trial = self.trial, None
        if t is None:
            return
        flow = t["flow"]
        self.trials.append({"label": t["label"], "flow": round(flow, 1), "alert": alert is not None, "type": alert,
                            "delay": round(time.monotonic() - t["start"], 1) if alert else None,
                            "correct": (alert is not None) == (t["label"] == "leak")})

    def new_loss(self):
        self.loss = {"lost_l": 0.0, "flow": self.rig.hydraulics()[2], "alert": False, "stopped": False, "open": True,
                     "ended": None}      # why the water stopped: leak / tank / pump / closed

    def end_loss(self, why):
        if self.loss and self.loss["open"]:
            self.loss.update(open=False, ended=why, stopped=why == "leak")

    def fault(self, name, on):
        with self.lock:
            if self.faults[name] == on:
                return
            self.faults[name] = on
            self.rig.pressure_sensor_ok = not self.faults["pressure"]
            self.rig.load_cell_mode = "missing" if self.faults["scale"] else "ok"
            self.rig.pump_broken = self.faults["pump"]
            self.event("fault", name=name, on=on)

    def control(self, tap=None, leak=None, refill=False):
        with self.lock:
            old_tap, old_leak = self.tap, self.leak
            self.tap = self.tap if tap is None else min(max(float(tap), 0), 1)
            self.leak = self.leak if leak is None else min(max(float(leak), 0), 1)
            set_taps(self.rig, self.tap, self.leak)
            _, q_tap, q_leak, _ = self.rig.hydraulics()
            if old_leak != self.leak:
                self.event("leak", flow=round(q_leak, 1), open=self.leak > 0)
                if self.leak and self.rig.pump_on and (not old_leak or self.loss is None):
                    self.new_loss()
                elif self.leak and self.loss and self.rig.pump_on:
                    self.loss["flow"] = q_leak
                elif not self.leak:
                    self.end_loss("closed")
                if self.leak and not old_leak:
                    self.end_trial()          # a leak during normal use starts a new trial
                    if self.rig.pump_on:
                        self.trial = {"label": "leak", "flow": q_leak, "start": time.monotonic()}
                elif not self.leak and self.trial and self.trial["label"] == "leak":
                    self.end_trial()
            if old_tap != self.tap:
                self.event("tap", flow=round(q_tap, 1), open=self.tap > 0)
                if self.tap and not old_tap and not self.leak and self.rig.pump_on:
                    self.trial = {"label": "normal", "flow": q_tap, "start": time.monotonic()}
                elif not self.tap and self.trial and self.trial["label"] == "normal":
                    self.end_trial()
            if refill:
                self.rig.tank_l, self.container_l = sim.TANK_CAPACITY_L, 0.0
                self.event("refill")

    def restart(self):
        """Close the taps, fill the tank, mark all alerts as handled and start the pump."""
        for name in FAULTS:
            self.fault(name, False)
        self.control(tap=0, leak=0, refill=True)
        self.call("POST", "/api/alerts/acknowledge-all", {}, user=True)
        with self.lock:
            self.alarm = self.trial = self.notice = self.loss = None
        self.pump("ON")

    def pump(self, action):
        self.call("POST", f"/api/devices/{self.device_id}/pump", {"action": action}, user=True)

    def step(self):
        with self.lock:
            before = self.rig.tank_l
            body = self.rig.step(DT)
            self.container_l += before - self.rig.tank_l
            if self.loss and self.loss["open"]:
                self.loss["lost_l"] += self.rig.true["leak"] / 60 * DT
            as_board(body)
            trial = self.trial
            if self.rig.local_stop_reason:
                self.stopped_by = self.rig.local_stop_reason
                self.end_loss("pump")
                self.event("dry_run")
        reply = self.call("POST", "/api/device/readings", body)
        command, findings = reply.get("command"), reply.get("findings", [])
        if self.wait_for_site(command, findings):
            command, findings = None, [f for f in findings if f["type"] not in LEAK_ALERTS]
        with self.lock:
            self.reading, self.online = body, True
            self.findings, self.leak_seen = findings, reply.get("leak_flow_lpm")
            self.turn = self.turn + 1 if self.findings or self.stopped_by else 0
            self.judge(self.findings, trial)
        if command:
            self.obey(command, self.findings)
            self.call("POST", f"/api/device/commands/{command['id']}/ack",
                      {"success": True, "pump_state": command["action"]})
        self.site.push(body)           # last: our own server decides first

    def wait_for_site(self, command, findings):
        """While connected, the website decides about a large leak, so that both show the same. If our own server were
        first and stopped the pump, the website could not finish measuring and would never report the leak.
        Our server repeats its command with every reading and takes over after SITE_WAIT_S."""
        stop = (command and command["action"] == "OFF" and command["source"] == "AUTO" and self.rig.pump_on
                and {f["type"] for f in findings if f["severity"] == "critical"} <= LEAK_ALERTS)
        if not stop or self.site.status != "on":
            self.held_since = None
            return False
        self.held_since = self.held_since or time.monotonic()
        return time.monotonic() - self.held_since < SITE_WAIT_S

    def judge(self, findings, trial):
        """What the alerts of a server mean for the status line, the trials and the lost water (lock held)."""
        found = [f for f in findings if f["type"] in LEAK_ALERTS]
        other = [f for f in findings if f["type"] not in LEAK_ALERTS]
        if other:
            worst = max(other, key=lambda f: f["severity"] == "critical")
            if self.notice is None or (self.notice["type"] != worst["type"] and
                                       (self.rig.pump_on or worst["severity"] == "critical")):
                self.notice = {"type": worst["type"], "severity": worst["severity"]}
                self.event("notice", type=worst["type"])
        elif self.rig.pump_on:
            self.notice = None
        if found and self.loss and self.loss["open"]:
            self.loss["alert"] = True
        if found:
            first = max(found, key=lambda f: f["severity"] == "critical")
            delay = None
            if trial is not None and trial is self.trial:
                delay = round(time.monotonic() - trial["start"], 1) if trial["label"] == "leak" else None
                self.end_trial(first["type"])
            if self.alarm is None or (first["severity"] == "critical" and self.alarm["severity"] != "critical"):
                self.alarm = {"type": first["type"], "severity": first["severity"], "message": first["message"],
                              "delay": delay if self.alarm is None else self.alarm["delay"]}
                self.event("alarm", type=first["type"], message=first["message"], delay=delay)
        elif self.rig.pump_on and not self.leak and self.alarm:
            self.alarm = None

    def obey(self, command, findings, site=False):
        """Switch the pump as a server says and note why."""
        on, auto = command["action"] == "ON", command["source"] == "AUTO"
        critical = {f["type"] for f in findings if f["severity"] == "critical"}
        with self.lock:
            changed = on != self.rig.pump_on
            if site and not changed:          # our own server was faster
                return
            if not on and changed:
                self.end_loss("leak" if auto and critical & LEAK_ALERTS else
                              "tank" if auto and "TANK_LOW" in critical else "pump")
            self.rig.pump_on = on
            if on or changed:
                self.event("pump", on=on, auto=auto, site=site, reason=command.get("reason"))
            if on:
                self.alarm = self.stopped_by = None
                if self.leak:
                    self.new_loss()
                if self.leak and self.trial is None:
                    self.trial = {"label": "leak", "flow": self.rig.hydraulics()[2], "start": time.monotonic()}
            elif self.trial and not auto:
                self.trial = None             # stopped by hand: not a finished trial

    def site_command(self, command, findings):
        """A command of the online website: the user pressed a button there, or that server found a leak."""
        with self.lock:
            if command["source"] == "AUTO" and command["action"] == "OFF" and self.rig.pump_on:
                self.judge(findings, self.trial)
            self.obey(command, findings, site=True)
        self.site.used()

    def run(self):
        while True:
            start = time.monotonic()
            try:
                self.step()
            except (urllib.error.URLError, OSError) as e:
                self.online = False
                logging.warning("virtual board: %s", e)
            time.sleep(max(0.1, DT - (time.monotonic() - start)))

    def state(self):
        with self.lock:
            p, q_tap, q_leak, q_ret = self.rig.hydraulics()
            done = self.trials
            alarms = [t for t in done if t["alert"]]
            return {
                "true": {"pressure": p, "tap": q_tap, "leak": q_leak, "return": q_ret},
                "tank_l": self.rig.tank_l, "tank_max_l": sim.TANK_CAPACITY_L, "container_l": self.container_l,
                "pump_on": self.rig.pump_on, "tap": self.tap, "leak": self.leak,
                "lcd": lcd_rows(self.reading, self.rig.pump_on, self.findings, self.leak_seen,
                                self.stopped_by, self.online, self.turn),
                "leak_seen": self.leak_seen,
                "reading": self.reading, "online": self.online, "alarm": self.alarm,
                "rules": self.rules, "faults": self.faults, "notice": self.notice, "loss": self.loss,
                "events": self.events[::-1], "trials": done[::-1][:8],
                "score": {"runs": len(done), "correct": sum(t["correct"] for t in done),
                          "alarms": len(alarms), "false": sum(t["label"] == "normal" for t in alarms)},
            }


def build():
    app = create_app()
    with app.app_context():
        db.create_all()
        user = User(name="Demo", email="demo@example.com", notify_email=False)
        user.set_password(secrets.token_urlsafe(24))
        db.session.add(user)
        db.session.flush()
        key = Device.new_api_key()
        device = Device(device_uid="virtual-rig", name="Sanal düzenek", owner_id=user.id, **RIG_SETTINGS)
        device.set_api_key(key)
        device.pump_curve = calibrated_curve()
        db.session.add(device)
        db.session.commit()
        token = create_access_token(identity=str(user.id))
        board = Board(device.id, key, token)
    test = KpiTest()

    @app.get("/duzenek")
    def rig_page():
        return (HERE / "duzenek.html").read_text(encoding="utf-8")

    @app.get("/duzenek/durum")
    def rig_state():
        return jsonify({**board.state(), "test": test.state(),
                        "site": {**board.site.state(), "url": SITE}})

    @app.post("/duzenek/ayar")
    def rig_control():
        body = request.get_json()
        board.site.used()
        if body.get("restart"):
            board.restart()
        elif body.get("pump") in ("ON", "OFF"):
            board.pump(body["pump"])
        elif body.get("fault") in FAULTS:
            board.fault(body["fault"], bool(body.get("on")))
        elif body.get("rules") in ("new", "team"):
            board.use_rules(body["rules"])
        elif isinstance(body.get("connect"), dict):
            board.site.connect(str(body["connect"].get("email", "")).strip().lower(),
                               str(body["connect"].get("password", "")))
        elif isinstance(body.get("site_on"), bool):
            board.site.switch(body["site_on"])
        elif body.get("test"):
            test.start()
        else:
            board.control(body.get("tap"), body.get("leak"), bool(body.get("refill")))
        return jsonify({**board.state(), "test": test.state(),
                        "site": {**board.site.state(), "url": SITE}})

    return app, board


def main():
    sys.stdout.reconfigure(errors="replace")      # Turkish letters on any console
    app, board = build()
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    logging.getLogger("app").setLevel(logging.WARNING)
    threading.Timer(0.8, board.start).start()
    if "--no-browser" not in sys.argv:
        threading.Timer(1.5, webbrowser.open, [BASE + "/duzenek"]).start()
    print(f"\n  Sanal düzenek açık: {BASE}/duzenek\n  Kapatmak için bu pencerede Ctrl+C\n", flush=True)
    app.run(host="127.0.0.1", port=PORT, threaded=True, debug=False)


if __name__ == "__main__":
    main()
