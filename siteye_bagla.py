"""Shows the simulation on the live website, in the user's own account.

The simulation is added to the account as a device ("Sanal düzenek") and sends its readings to the
online server like the real board does. The password is used once, to sign in, and is never stored or
logged. Only the key of this one virtual device is kept, in .site_baglantisi.json (readable by the
user of this computer only).
"""
import json
import logging
import os
import secrets
import threading
import time
import urllib.error
import urllib.request

UID = "virtual-rig-"
NAME = "Sanal düzenek (simülasyon)"
OFF_EVERY_S = 10          # pump off: nothing changes, so send less often
VERSION = 2               # what the readings mean; a device calibrated for an older version must sign in once more
# The pump keeps the water moving all the time, so flow without a stop or at night is normal for this device.
FLOW_SETTINGS = {"min_flow_lpm": 20, "night_flow_lpm": 20}
REFILL_G = 150            # the tank got this much heavier: it was refilled
IDLE_S = 2 * 3600         # nobody used the simulation for this long: stop filling the team's database


class LinkError(Exception):
    """str(e) is one of: login, server, removed, calibration, refused."""


def for_site(body):
    """The website's "Water flow rate" shows all the water moving in the line, also when the tap is closed:
    tap + return line. The used water (tap_volume_l) stays the tap water only, so usage and leaks are still right."""
    return {**body, "tap_flow_lpm": round(body["tap_flow_lpm"] + body["return_flow_lpm"], 2)}


class SiteLink:
    def __init__(self, server, file, settings, calibration, on_reply):
        self.server, self.file = server.rstrip("/"), file
        self.settings, self.calibration = {**settings, **FLOW_SETTINGS}, calibration      # device settings; function: calibration readings
        self.on_reply = on_reply                                     # on_reply(command, findings)
        self.cond = threading.Condition()
        self.status, self.error, self.progress = "none", None, 0
        self.saved = self._load()
        self.pending, self.last_sent, self.last_on, self.sent = None, 0.0, None, 0
        self.last_weight = None
        self.last_use = time.monotonic()
        if self.saved:
            self.status = "waiting" if self.saved.get("on", True) else "paused"
        threading.Thread(target=self._run, daemon=True).start()

    # -- saved connection
    def _load(self):
        try:
            saved = json.loads(self.file.read_text(encoding="utf-8"))
            return saved if saved["server"] == self.server and saved["key"] else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _save(self):
        fd = os.open(self.file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.saved, f)

    # -- calls to the online server
    def call(self, method, path, body=None, token=None, key=None, timeout=90):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if key:
            headers["X-API-Key"] = key
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.server + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:     # a sleeping server needs up to a minute
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise LinkError("removed" if key else "login") from None
            if e.code >= 500 or e.code == 429:
                raise LinkError("server") from None
            raise LinkError("refused") from None
        except (OSError, ValueError):
            raise LinkError("server") from None

    # -- connecting
    def connect(self, email, password):
        with self.cond:
            if self.status in ("connecting", "calibrating"):
                return
            self.status, self.error, self.progress, self.pending = "connecting", None, 0, None
        threading.Thread(target=self._connect, args=(email, password), daemon=True).start()

    def _connect(self, email, password):
        try:
            token = self.call("POST", "/api/auth/login", {"email": email, "password": password})["access_token"]
            del password
            devices = self.call("GET", "/api/devices", token=token)["devices"]
            mine = next((d for d in devices if d["device_uid"].startswith(UID)), None)
            if mine:                       # connected before: same device, new key
                self.call("PATCH", f"/api/devices/{mine['id']}", {"settings": self.settings}, token=token)
                key = self.call("POST", f"/api/devices/{mine['id']}/rotate-key", {}, token=token)["api_key"]
            else:
                reply = self.call("POST", "/api/devices", {"device_uid": UID + secrets.token_hex(4), "name": NAME,
                                                           "settings": self.settings}, token=token)
                mine, key = reply["device"], reply["api_key"]
            with self.cond:                # keep the key at once: the old one is invalid from now on
                self.saved = {"server": self.server, "email": email, "device_id": mine["id"], "key": key, "on": True, "version": 0,
                              "hidden_by": devices[0]["name"] if devices and devices[0]["id"] != mine["id"] else None}
                self._save()
            self._calibrate(mine["id"], token, key)
            with self.cond:
                self.saved["version"] = VERSION
                self._save()
                self.status, self.sent, self.last_on, self.last_use = "waiting", 0, None, time.monotonic()
        except LinkError as e:
            self._fail(str(e))
        except Exception:
            logging.exception("connecting to the website failed")
            self._fail("refused")

    def _fail(self, error):
        with self.cond:
            self.error = error
            self.status = "paused" if self.saved else "none"

    def _calibrate(self, device_id, token, key):
        """The same leak calibration the team does on the rig: tap closed, half open, open."""
        with self.cond:
            self.status = "calibrating"
        path = f"/api/devices/{device_id}/leak-calibration"
        self.call("POST", path, {"action": "start"}, token=token)
        try:
            readings = [for_site(b) for b in self.calibration()]
            for i, body in enumerate(readings):
                self.call("POST", "/api/device/readings", body, key=key)
                self.progress = (i + 1) / len(readings)
            self.call("POST", path, {"action": "finish"}, token=token)
        except LinkError as e:
            try:
                self.call("POST", path, {"action": "cancel"}, token=token)
            except LinkError:
                pass
            raise LinkError("calibration" if str(e) == "refused" else str(e)) from None
        # Pump off once, so that the calibration is not taken as the history of the next run.
        self.call("POST", "/api/device/readings", {**readings[0], "pump_state": "OFF", "pressure": 0.0,
                                                   "tap_flow_lpm": 0.0, "return_flow_lpm": 0.0}, key=key)

    def switch(self, on):
        with self.cond:
            if self.saved and self.status in ("waiting", "on", "offline", "paused"):
                self.saved["on"], self.pending, self.error = on, None, None
                self._save()
                self.status, self.last_use, self.last_on = "waiting" if on else "paused", time.monotonic(), None

    def used(self):
        self.last_use = time.monotonic()

    def _idle(self):
        return time.monotonic() - self.last_use > IDLE_S

    # -- readings
    def push(self, body):
        """Called with every reading. Never waits for the internet."""
        with self.cond:
            if self.status not in ("waiting", "on", "offline") or self._idle():
                return
            body = for_site(body)
            on = body["pump_state"] == "ON"
            if (not on and self.last_on is False and self.pending is None and not body.get("local_stop_reason")
                    and time.monotonic() - self.last_sent < OFF_EVERY_S):
                return
            if self.pending:               # the server is slow: send the newest values, but lose no water
                for name in ("tap_volume_l", "return_volume_l"):
                    body[name] = round((body.get(name) or 0) + (self.pending.get(name) or 0), 4)
                body["local_stop_reason"] = body.get("local_stop_reason") or self.pending.get("local_stop_reason")
            self.pending = body
            self.cond.notify()

    def _run(self):
        while True:
            with self.cond:
                while self.pending is None:
                    self.cond.wait()
                body, self.pending = self.pending, None
                if not self.saved:
                    continue
                key = self.saved["key"]
            try:
                weight = body.get("tank_weight_g")
                if (body["pump_state"] == "ON" and self.last_on is not True and weight is not None
                        and self.last_weight is not None and weight - self.last_weight > REFILL_G):
                    # Refilled while the pump was off: the server takes the median of three weights, so with the
                    # few readings of a stopped pump it would still see the empty tank and stop the pump again.
                    self.call("POST", "/api/device/readings",
                              {**body, "pump_state": "OFF", "pressure": 0.0, "tap_flow_lpm": 0.0, "return_flow_lpm": 0.0,
                               "tap_volume_l": 0.0, "return_volume_l": 0.0, "local_stop_reason": None}, key=key)
                reply = self.call("POST", "/api/device/readings", body, key=key)
                self.last_weight = weight if weight is not None else self.last_weight
                with self.cond:
                    if self.status not in ("waiting", "on", "offline") or key != self.saved["key"]:
                        continue           # switched off meanwhile
                    self.status, self.error = "on", None
                    self.sent, self.last_sent, self.last_on = self.sent + 1, time.monotonic(), body["pump_state"] == "ON"
                command = reply.get("command")
                if command:
                    self.on_reply(command, reply.get("findings", []))
                    self.last_on = None    # report the new pump state at once
                    self.call("POST", f"/api/device/commands/{command['id']}/ack",
                              {"success": True, "pump_state": command["action"]}, key=key)
            except LinkError as e:
                with self.cond:
                    if self.status not in ("waiting", "on", "offline"):
                        continue
                    self.error = str(e)
                    if self.error == "removed":        # device deleted or key changed: sign in again
                        self.saved, self.status = None, "none"
                    else:
                        self.status = "offline"
                time.sleep(3)
            except Exception:
                logging.exception("sending to the website failed")
                time.sleep(3)

    def state(self):
        with self.cond:
            name, _, domain = (self.saved or {}).get("email", "").partition("@")
            live = self.status in ("waiting", "on", "offline")
            return {"status": "idle" if live and self._idle() else self.status, "error": self.error,
                    "progress": self.progress, "account": f"{name[:2]}…@{domain}" if domain else None,
                    "hidden_by": (self.saved or {}).get("hidden_by"), "sent": self.sent,
                    "old": bool(self.saved) and self.saved.get("version") != VERSION}
