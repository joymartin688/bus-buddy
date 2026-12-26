#!/usr/bin/env python3
"""Bus Buddy: a bus tracker prototype with a real backend.

    python3 server.py            open the app on this computer
    python3 server.py --phone    also let phones on the same Wi-Fi open it
    python3 server.py --reset-password someone@example.com

Needs Python 3.9 or newer and nothing else. Data is kept in data/busbuddy.db.
"""
import argparse
import getpass
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import transit
from transit import CROWD, LINE, LINES, MIN, STOPS

HERE = os.path.dirname(os.path.abspath(__file__))
PUBLIC = os.path.join(HERE, "public")
DATA = os.environ.get("BUSBUDDY_DATA") or os.path.join(HERE, "data")
DRIVER_CODE = os.environ.get("BUSBUDDY_DRIVER_CODE", "TRANSIT")
HASH_ROUNDS = 600000
SPEEDS = (1, 10, 30)
KINDS = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".svg": "image/svg+xml", ".woff2": "font/woff2", ".txt": "text/plain; charset=utf-8"}
GPS_QUIET = transit.GPS_QUIET          # seconds without a GPS update before riders are told

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE, name TEXT, pass TEXT,
  role TEXT NOT NULL DEFAULT 'guest', contact_name TEXT, contact_phone TEXT, created REAL);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user INTEGER NOT NULL, expires REAL);
CREATE TABLE IF NOT EXISTS alerts(id INTEGER PRIMARY KEY, user INTEGER, kind TEXT, trip TEXT, stop INTEGER,
  minutes INTEGER, state TEXT DEFAULT 'active', created REAL);
CREATE TABLE IF NOT EXISTS follows(user INTEGER, trip TEXT, stop INTEGER, told REAL, PRIMARY KEY(user, trip, stop));
CREATE TABLE IF NOT EXISTS notes(id INTEGER PRIMARY KEY, user INTEGER, kind TEXT, title TEXT, body TEXT,
  trip TEXT, stop INTEGER, at REAL, seen INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS reports(id INTEGER PRIMARY KEY, user INTEGER, trip TEXT, minutes REAL, reason TEXT, at REAL);
CREATE TABLE IF NOT EXISTS crowd(user INTEGER, trip TEXT, level INTEGER, at REAL, PRIMARY KEY(user, trip));
CREATE TABLE IF NOT EXISTS ratings(user INTEGER, trip TEXT, line TEXT, stars INTEGER, comment TEXT, at REAL,
  PRIMARY KEY(user, trip));
CREATE TABLE IF NOT EXISTS drives(trip TEXT PRIMARY KEY, user INTEGER, mode TEXT, started REAL, ended REAL);
CREATE INDEX IF NOT EXISTS notes_user ON notes(user, id);
CREATE INDEX IF NOT EXISTS alerts_state ON alerts(state);
"""


class Problem(Exception):
    """An error the person should read. Sent as {"error": ...}."""

    def __init__(self, text, status=400):
        super().__init__(text)
        self.status = status


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), HASH_ROUNDS).hex()
    return salt + "$" + digest


def check_password(password, stored):
    return hmac.compare_digest(hash_password(password, stored.split("$")[0]), stored)


class App:
    def __init__(self, folder=DATA):
        os.makedirs(folder, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(os.path.join(folder, "busbuddy.db"), check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.engine = transit.Engine()
        self.tries = {}
        self.no_user = hash_password("nobody")
        self.base, self.real, self.speed = 0, 0, 1      # every start is in real time
        self.run("DELETE FROM reports WHERE at>?", self.now())      # left over from a fast demo clock
        self.run("DELETE FROM crowd WHERE at>?", self.now())
        # Old rows, and rows for trips that left the timetable after an edit, are dropped.
        for table in ("alerts", "follows", "reports", "drives", "crowd"):
            for r in self.rows("SELECT DISTINCT trip FROM " + table):
                t = self.engine.trip(r["trip"])
                if not t or abs(t.start - self.now()) > 2 * 86400:
                    self.run("DELETE FROM %s WHERE trip=?" % table, r["trip"])
        for r in self.rows("SELECT * FROM reports"):
            self.engine.holds.setdefault(r["trip"], []).append([r["at"], r["minutes"] * MIN, r["reason"]])
        # A GPS trip can't survive a restart: the phone has to share again.
        self.run("UPDATE drives SET ended=? WHERE ended IS NULL", self.now())
        for email, name, role in (("rider@demo.bus", "Demo Rider", "rider"), ("driver@demo.bus", "Demo Driver", "driver")):
            if not self.one("SELECT 1 FROM users WHERE email=?", email):
                self.run("INSERT INTO users(email,name,pass,role,created) VALUES(?,?,?,?,?)",
                         email, name, hash_password("busbuddy123"), role, time.time())

    # ---- small database helpers ---------------------------------------
    def run(self, sql, *args):
        with self.lock:
            return self.db.execute(sql, args)

    def rows(self, sql, *args):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def one(self, sql, *args):
        with self.lock:
            return self.db.execute(sql, args).fetchone()

    # ---- the clock (it can run faster for a demo) -----------------------
    def now(self):
        return self.base + (time.time() - self.real) * self.speed

    def set_speed(self, speed):
        if speed not in SPEEDS:
            raise Problem("Pick one of the listed speeds.")
        if speed != 1 and self.one("SELECT 1 FROM drives WHERE mode='gps' AND ended IS NULL"):
            raise Problem("A driver is sharing a real GPS location, so the clock has to stay in real time.", 409)
        now = self.now()
        if speed == 1:                      # back to the real time
            self.base = self.real = 0
            real = self.now()
            for r in self.rows("SELECT * FROM reports WHERE at>?", real):
                self.drop_report(r)
            self.run("UPDATE drives SET ended=? WHERE ended IS NULL", real)
            self.run("DELETE FROM crowd WHERE at>?", real)
        else:
            self.base, self.real = now, time.time()
        self.speed = speed
        self.engine.views.clear()

    def drop_report(self, r):
        self.run("DELETE FROM reports WHERE id=?", r["id"])
        self.engine.holds[r["trip"]] = [h for h in self.engine.holds.get(r["trip"], []) if h[0] != r["at"]]
        self.engine.views.clear()

    # ---- accounts --------------------------------------------------------
    def user_for(self, token):
        if not token:
            return None
        key = hashlib.sha256(token.encode()).hexdigest()
        return self.one("SELECT users.* FROM sessions JOIN users ON users.id=sessions.user "
                        "WHERE token=? AND expires>?", key, time.time())

    def new_session(self, user, days=1):
        token = secrets.token_urlsafe(32)
        self.run("INSERT INTO sessions VALUES(?,?,?)", hashlib.sha256(token.encode()).hexdigest(), user,
                 time.time() + days * 86400)
        return token

    def new_guest(self):
        return self.run("INSERT INTO users(name,role,created) VALUES('Guest','guest',?)", time.time()).lastrowid

    def register(self, guest, d):
        name, email = text(d, "name", 60), text(d, "email", 120).lower()
        password = str(d.get("password") or "")
        if not name:
            raise Problem("Enter your name.")
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise Problem("Enter a valid email address.")
        if not 8 <= len(password) <= 200:
            raise Problem("Use a password with at least 8 characters.")
        role = "rider"
        if d.get("driver"):
            self.slow_down("code")
            if not hmac.compare_digest(text(d, "code", 60).upper().encode(), DRIVER_CODE.upper().encode()):
                self.failed("code")
                raise Problem("That driver code is not right. Ask your bus operator for it.")
            role = "driver"
        hashed = hash_password(password)
        with self.lock:
            if self.one("SELECT 1 FROM users WHERE email=?", email):
                raise Problem("An account with that email already exists. Log in instead.", 409)
            if guest and guest["role"] == "guest":     # keep the guest's alerts
                self.run("UPDATE users SET email=?,name=?,pass=?,role=? WHERE id=?", email, name, hashed, role, guest["id"])
                self.run("DELETE FROM sessions WHERE user=?", guest["id"])
                return guest["id"]
            return self.run("INSERT INTO users(email,name,pass,role,created) VALUES(?,?,?,?,?)",
                            email, name, hashed, role, time.time()).lastrowid

    def login(self, guest, d):
        email = text(d, "email", 120).lower()
        self.slow_down(email)
        u = self.one("SELECT * FROM users WHERE email=?", email)
        if not check_password(str(d.get("password") or "")[:200], u["pass"] if u else self.no_user) or not u:
            self.failed(email)
            raise Problem("Email or password is not right.", 401)
        self.tries.pop(email, None)
        if guest and guest["role"] == "guest":         # bring the guest's alerts along
            for table in ("alerts", "notes"):
                self.run("UPDATE %s SET user=? WHERE user=?" % table, u["id"], guest["id"])
            for table in ("follows", "crowd", "ratings"):
                self.run("UPDATE OR IGNORE %s SET user=? WHERE user=?" % table, u["id"], guest["id"])
        return u["id"]

    def slow_down(self, key):
        recent = [t for t in self.tries.get(key, []) if t > time.time() - 600]
        self.tries[key] = recent
        if len(recent) >= 8:
            raise Problem("Too many tries. Wait 10 minutes and try again.", 429)

    def failed(self, key):
        self.tries.setdefault(key, []).append(time.time())

    # ---- things riders see -------------------------------------------------
    def crowd(self, t, i, now):
        """Rider reports from the last 45 minutes win over the estimate."""
        got = self.rows("SELECT level FROM crowd WHERE trip=? AND at BETWEEN ? AND ?", t.id, now - 45 * MIN, now + 1)
        if got:
            return {"level": round(sum(r["level"] for r in got) / len(got)), "from": "riders", "count": len(got)}
        return {"level": self.engine.crowd(t, i), "from": "estimate"}

    def brief(self, t, now):
        v = self.engine.view(t, now)
        return {"id": t.id, "line": t.line["code"], "dir": t.dir, "to": t.stops[-1], "state": v["state"],
                "lat": round(v["pos"][0], 6), "lon": round(v["pos"][1], 6), "delay": round(v["delay"] / MIN),
                "next": t.stops[v["next"]], "eta": v["etas"][v["next"]], "crowd": self.crowd(t, v["i"], now)["level"],
                "stale": v["stale"], "source": v["source"], "reason": v["reason"]}

    def init(self, user):
        roads = {}
        for l in LINES:
            pts = []
            for a, b in zip(l["stops"], l["stops"][1:]):
                pts += self.engine.shape(a, b)[0]
            roads[l["code"]] = [[round(p[0], 5), round(p[1], 5)] for p in pts]
        return {"stops": [{"id": i, "name": s[0], "lat": s[1], "lon": s[2]} for i, s in enumerate(STOPS)],
                "lines": LINES, "roads": roads, "roadsVersion": self.engine.roads_version, "crowd": CROWD,
                "speeds": SPEEDS, "user": self.me(user), "clock": self.clock()}

    def clock(self):
        return {"now": self.now(), "speed": self.speed, "traffic": transit.traffic_word(self.now())}

    def me(self, u):
        if not u or u["role"] == "guest":
            return None
        return {"name": u["name"], "email": u["email"], "role": u["role"],
                "contactName": u["contact_name"] or "", "contactPhone": u["contact_phone"] or ""}

    def live(self, user, since):
        now = self.now()
        # Look an hour ahead too: a driver sharing GPS may have set off before the timetable says.
        buses = [self.brief(t, now) for t in self.engine.relevant(now, 3600) if self.engine.view(t, now)["state"] == "running"]
        out = {"clock": self.clock(), "buses": buses,
               "roadsVersion": self.engine.roads_version, "news": self.news(now), "notes": [], "unread": 0, "last": 0}
        if user:
            last = self.one("SELECT max(id) m FROM notes WHERE user=?", user["id"])["m"] or 0
            out["last"] = last
            if since >= 0:
                out["notes"] = [dict(r) for r in self.rows("SELECT * FROM notes WHERE user=? AND id>? ORDER BY id", user["id"], since)]
            out["unread"] = self.one("SELECT count(*) c FROM notes WHERE user=? AND seen=0", user["id"])["c"]
        return out

    def news(self, now):
        """Delays reported by drivers on buses that are still running."""
        out = []
        for r in self.rows("SELECT * FROM reports WHERE at BETWEEN ? AND ? ORDER BY at DESC", now - 3 * 3600, now + 1):
            t = self.engine.trip(r["trip"])
            v = self.engine.view(t, now)
            if v["state"] != "done":
                out.append({"trip": t.id, "line": t.line["code"], "to": t.stops[-1], "near": t.stops[v["i"]],
                            "minutes": r["minutes"], "reason": r["reason"], "at": r["at"]})
        return out[:5]

    def board(self, stop, now, code=None):
        """Next buses from a stop, grouped by line and direction."""
        groups = {}
        for t in self.engine.relevant(now, 2 * 3600, code):
            if stop not in t.stops[:-1]:
                continue
            k = t.stops.index(stop)
            v = self.engine.view(t, now)
            if v["stale"] or v["passed"][k] or v["state"] == "done":
                continue
            groups.setdefault((t.line["code"], t.dir), []).append((v["etas"][k], t, v, k))
        out = []
        for (c, d), got in groups.items():
            got.sort(key=lambda g: g[0])
            out.append({"line": c, "dir": d, "to": got[0][1].stops[-1], "buses": [
                {"trip": t.id, "source": v["source"], "eta": eta, "sched": t.sched[k][0], "delay": round((eta - t.sched[k][0]) / MIN),
                 "crowd": self.crowd(t, k, now)["level"], "reason": v["reason"], "state": v["state"]}
                for eta, t, v, k in got[:4]]})
        return sorted(out, key=lambda g: g["buses"][0]["eta"])

    def near(self, lat, lon, now):
        got = sorted((transit.km_between((lat, lon), (s[1], s[2])), i) for i, s in enumerate(STOPS))[:6]
        return [{"stop": i, "km": round(km, 2), "walk": max(1, round(km * 1.25 / 4.8 * 60)),
                 "lines": [l["code"] for l in LINES if i in l["stops"]], "board": self.board(i, now)[:3]} for km, i in got]

    def need_trip(self, tid):
        t = self.engine.trip(tid) if tid else None
        if not t or abs(t.start - self.now()) > 2 * 86400:
            raise Problem("That bus is no longer in the timetable.", 404)
        return t

    def trip_page(self, user, tid, stop, dest):
        t, now = self.need_trip(tid), self.now()
        v = self.engine.view(t, now)
        n = len(t.stops)
        if stop not in t.stops[:-1]:
            stop = t.stops[min(v["next"], n - 2)]
        k = t.stops.index(stop)
        if dest not in t.stops[k + 1:]:
            dest = None
        me = user["id"] if user else 0
        drive = self.one("SELECT mode FROM drives WHERE trip=? AND ended IS NULL", tid)
        rating = self.one("SELECT avg(stars) a, count(*) c FROM ratings WHERE line=?", t.line["code"])
        out = {"id": tid, "line": t.line["code"], "dir": t.dir, "to": t.stops[-1], "state": v["state"], "i": v["i"],
               "f": round(v["f"], 3), "next": v["next"], "delay": round((v["etas"][k] - t.sched[k][0]) / MIN),
               "reason": v["reason"], "held": v["held"], "source": v["source"], "driver": bool(drive), "lat": v["pos"][0], "lon": v["pos"][1],
               "quiet": round(now - v["seen"]) if v["stale"] else 0,
               "crowd": self.crowd(t, max(k, v["i"]), now), "stop": stop, "dest": dest,
               "stops": [{"id": s, "sched": t.sched[j][0], "eta": v["etas"][j], "passed": v["passed"][j]}
                         for j, s in enumerate(t.stops)],
               "alerts": [dict(r) for r in self.rows("SELECT id,kind,stop,minutes FROM alerts WHERE user=? AND trip=? AND state='active'", me, tid)],
               "following": bool(self.one("SELECT 1 FROM follows WHERE user=? AND trip=? AND stop=?", me, tid, stop)),
               "myRating": (self.one("SELECT stars FROM ratings WHERE user=? AND trip=?", me, tid) or {"stars": 0})["stars"],
               "rating": round(rating["a"], 1) if rating["c"] else None, "ratings": rating["c"], "others": [], "better": None}
        for g in self.board(stop, now, t.line["code"]):
            if g["dir"] == t.dir:
                out["others"] = g["buses"]
        late, full = out["delay"] >= 5, out["crowd"]["level"] == 2
        if (late or full) and not v["passed"][k]:
            out["better"] = self.better(t, k, dest, v, now, full)
        return out

    def better(self, t, k, dest, v, now, full):
        """Another way to the same place that arrives sooner, or is less crowded and nearly as fast."""
        end = dest if dest is not None else t.stops[-1]
        arrive = v["etas"][t.stops.index(end)]
        for j in self.engine.plan(t.stops[k], end, now + MIN, now, limit=4, rides=2):
            if any(l["trip"] == t.id for l in j["legs"]):
                continue
            first = self.engine.trip(j["legs"][0]["trip"])
            sooner = round((arrive - j["arrive"]) / MIN)
            roomier = full and self.crowd(first, j["legs"][0]["on"], now)["level"] < 2 and sooner >= -20
            if sooner >= 2 or roomier:
                return {"trip": first.id, "line": first.line["code"], "to": first.stops[-1], "eta": j["legs"][0]["leave"],
                        "arrive": j["arrive"], "end": end, "sooner": sooner, "roomier": bool(roomier), "changes": j["changes"]}
        return None

    def plan(self, a, b, walk, after):
        now = self.now()
        if a == b:
            raise Problem("Pick two different stops.")
        leave = now + (after + walk) * MIN
        out = self.engine.plan(a, b, leave, now, limit=5)
        for j in out:
            j["leaveHome"] = j["leave"] - walk * MIN
            for l in j["legs"]:
                l["delay"] = round(l["delay"] / MIN)
                l["crowd"] = self.crowd(self.engine.trip(l["trip"]), l["on"], now)["level"]
            j["crowd"] = max(l["crowd"] for l in j["legs"])
        if out:
            out[0]["tag"] = "Fastest"
            few = min(out, key=lambda j: j["changes"])
            if few["changes"] < out[0]["changes"]:
                few.setdefault("tag", "Fewest changes")
            calm = min(out, key=lambda j: j["crowd"])
            if calm["crowd"] < out[0]["crowd"]:
                calm.setdefault("tag", "Less crowded")
        return {"options": out, "walk": walk}

    # ---- alerts ------------------------------------------------------------
    def note(self, user, kind, title, body, trip, stop):
        self.run("INSERT INTO notes(user,kind,title,body,trip,stop,at) VALUES(?,?,?,?,?,?,?)",
                 user, kind, title, body, trip, stop, self.now())

    def add_alert(self, uid, tid, stop, kind, minutes):
        t, now = self.need_trip(tid), self.now()
        if kind not in ("arrive", "getoff") or stop not in t.stops or not 1 <= minutes <= 60:
            raise Problem("That alert is not possible.")
        k = t.stops.index(stop)
        v = self.engine.view(t, now)
        if v["passed"][k] or v["state"] == "done":
            raise Problem("The bus has already passed %s." % STOPS[stop][0], 409)
        if v["etas"][k] - now <= minutes * MIN:
            raise Problem("The bus is already less than %d min from %s." % (minutes, STOPS[stop][0]), 409)
        if self.one("SELECT count(*) c FROM alerts WHERE user=? AND state='active'", uid)["c"] >= 40:
            raise Problem("You have a lot of alerts. Remove some first.")
        if kind == "getoff":        # one get-off reminder per bus
            self.run("UPDATE alerts SET state='cancelled' WHERE user=? AND trip=? AND kind='getoff' AND state='active'", uid, tid)
        if not self.one("SELECT 1 FROM alerts WHERE user=? AND trip=? AND stop=? AND kind=? AND minutes=? AND state='active'",
                        uid, tid, stop, kind, minutes):
            self.run("INSERT INTO alerts(user,kind,trip,stop,minutes,created) VALUES(?,?,?,?,?,?)", uid, kind, tid, stop, minutes, now)
        if kind == "arrive":
            self.follow(uid, tid, stop, True)

    def follow(self, uid, tid, stop, on):
        t = self.need_trip(tid)
        if stop not in t.stops:
            raise Problem("That bus does not go there.")
        if not on:
            self.run("DELETE FROM follows WHERE user=? AND trip=? AND stop=?", uid, tid, stop)
            return
        k = t.stops.index(stop)
        v = self.engine.view(t, self.now())
        if v["passed"][k]:
            raise Problem("The bus has already passed %s." % STOPS[stop][0], 409)
        self.run("INSERT OR IGNORE INTO follows VALUES(?,?,?,?)", uid, tid, stop, max(0, (v["etas"][k] - t.sched[k][0]) / MIN))

    def tick(self):
        """Runs every second: send the alerts that are due."""
        now = self.now()
        for a in self.rows("SELECT * FROM alerts WHERE state='active'"):
            t = self.engine.trip(a["trip"])
            v = self.engine.view(t, now)
            if v["stale"]:
                continue
            k = t.stops.index(a["stop"])
            name, bus = STOPS[a["stop"]][0], bus_name(t)
            left = (v["etas"][k] - now) / MIN
            if v["state"] == "done" and not v["passed"][k]:
                state = "ended"                 # the driver ended the trip early
            elif v["passed"][k] or left <= a["minutes"]:
                state = "sent"
                mins = max(1, round(left))
                if a["kind"] == "getoff":
                    if v["passed"][k] and now - v["etas"][k] > 5 * MIN:
                        pass                    # the server was off; too late to be useful
                    elif v["passed"][k]:
                        self.note(a["user"], "getoff", "Get off now", "%s is at %s." % (bus, name), t.id, a["stop"])
                    else:
                        self.note(a["user"], "getoff", "Get off at " + name, "%s reaches %s in about %d min." % (bus, name, mins), t.id, a["stop"])
                elif not v["passed"][k]:
                    self.note(a["user"], "arrive", "%s is %d min away" % (t.line["code"], mins),
                              "%s reaches %s at %s." % (bus, name, clock(v["etas"][k])), t.id, a["stop"])
            else:
                continue
            self.run("UPDATE alerts SET state=? WHERE id=?", state, a["id"])
        for f in self.rows("SELECT * FROM follows"):
            t = self.engine.trip(f["trip"])
            v = self.engine.view(t, now)
            if v["stale"]:
                continue
            k = t.stops.index(f["stop"])
            name, late = STOPS[f["stop"]][0], (v["etas"][k] - t.sched[k][0]) / MIN
            if v["state"] == "done" and not v["passed"][k]:
                self.note(f["user"], "delay", "%s ended early" % t.line["code"],
                          "The driver ended this trip before %s. Look for the next bus." % name, t.id, f["stop"])
            elif v["passed"][k]:
                if now - v["etas"][k] < 5 * MIN:
                    self.note(f["user"], "here", "Your bus is here", "%s is at %s." % (bus_name(t), name), t.id, f["stop"])
            else:
                if late - f["told"] >= 5:
                    self.delay_note(f["user"], t, f["stop"], late, v)
                elif f["told"] >= 5 and late <= 2:
                    self.note(f["user"], "ok", "%s is back on time" % t.line["code"],
                              "It should reach %s at %s." % (name, clock(v["etas"][k])), t.id, f["stop"])
                else:
                    continue
                self.run("UPDATE follows SET told=? WHERE user=? AND trip=? AND stop=?", max(0, late), f["user"], t.id, f["stop"])
                continue
            self.run("DELETE FROM follows WHERE user=? AND trip=? AND stop=?", f["user"], t.id, f["stop"])
        # A driver's trip that reached its last stop is finished.
        for d in self.rows("SELECT * FROM drives WHERE ended IS NULL"):
            if self.engine.view(self.engine.trip(d["trip"]), now)["state"] == "done":
                self.run("UPDATE drives SET ended=? WHERE trip=?", now, d["trip"])

    def delay_note(self, uid, t, stop, late, v):
        k = t.stops.index(stop)
        self.note(uid, "delay", "%s is %d min late" % (t.line["code"], round(late)), "%sNew time at %s: %s." % (
            v["reason"] + ". " if v["reason"] else "", STOPS[stop][0], clock(v["etas"][k])), t.id, stop)

    # ---- driver mode -----------------------------------------------------------
    def drive_of(self, uid):
        return self.one("SELECT * FROM drives WHERE user=? AND ended IS NULL", uid)

    def driver_page(self, user, code, d):
        now, cur = self.now(), self.drive_of(user["id"])
        if not cur:
            taken = {r["trip"] for r in self.rows("SELECT trip FROM drives")}
            got = []
            for t in self.engine.relevant(now, 45 * MIN, code):
                v = self.engine.view(t, now)
                if t.dir == d and v["state"] != "done" and t.id not in taken:
                    got.append({"trip": t.id, "start": t.start, "state": v["state"], "near": t.stops[v["i"]], "to": t.stops[-1]})
            return {"trips": sorted(got, key=lambda g: abs(g["start"] - now))[:6]}
        t = self.engine.trip(cur["trip"])
        v = self.engine.view(t, now)
        waiting = {r["stop"]: r["c"] for r in self.rows("SELECT stop, count(DISTINCT user) c FROM follows WHERE trip=? GROUP BY stop", t.id)}
        off = {r["stop"]: r["c"] for r in self.rows("SELECT stop, count(DISTINCT user) c FROM alerts WHERE trip=? AND kind='getoff' AND state='active' GROUP BY stop", t.id)}
        got = self.engine.gps.get(t.id)
        return {"trip": {"id": t.id, "line": t.line["code"], "to": t.stops[-1], "mode": cur["mode"], "state": v["state"],
                         "start": t.start, "delay": round(v["delay"] / MIN), "held": v["held"], "reason": v["reason"],
                         "fix": round(now - got["at"]) if got else None,
                         "stops": [{"id": s, "eta": v["etas"][j], "passed": v["passed"][j], "waiting": waiting.get(s, 0),
                                    "off": off.get(s, 0)} for j, s in enumerate(t.stops)]}}

    def drive_start(self, user, tid, mode):
        t = self.need_trip(tid)
        if mode not in ("sim", "gps"):
            raise Problem("Pick how to share the location.")
        if mode == "gps" and self.speed != 1:
            raise Problem("Set the demo clock to real time before sharing a real location.", 409)
        if self.drive_of(user["id"]):
            raise Problem("End your current trip first.", 409)
        if self.one("SELECT 1 FROM drives WHERE trip=?", tid):
            raise Problem("Another driver has already taken this trip.", 409)
        v = self.engine.view(t, self.now())
        if v["state"] == "done" or t.start - self.now() > 3600:
            raise Problem("That trip can't be started now.", 409)
        self.run("INSERT INTO drives VALUES(?,?,?,?,NULL)", tid, user["id"], mode, self.now())

    def drive_gps(self, user, lat, lon):
        cur = self.drive_of(user["id"])
        if not cur or cur["mode"] != "gps":
            raise Problem("Start a trip with GPS first.", 409)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise Problem("That location is not valid.")
        km = self.engine.set_gps(cur["trip"], lat, lon, self.now())
        if km is None:
            raise Problem("GPS moved backwards along the route. Check the direction of travel.", 409)
        if km > 3:
            seen = "its last good location" if cur["trip"] in self.engine.gps else "the simulated bus"
            raise Problem("This phone is %s km from the route, so riders see %s." % (format(round(km), ","), seen), 409)

    def drive_report(self, user, minutes, reason):
        cur = self.drive_of(user["id"])
        if not cur:
            raise Problem("Start a trip first.", 409)
        if not 1 <= minutes <= 60 or reason not in ("Heavy traffic", "Breakdown", "Road blocked", "Crowded stops"):
            raise Problem("Pick a reason and a delay.")
        t, now = self.engine.trip(cur["trip"]), self.now()
        held = self.engine.holds.setdefault(t.id, [])
        if sum(h[1] for h in held) + minutes * MIN > 3 * 3600:
            raise Problem("This trip already has 3 hours of reported delay. End the trip instead.")
        self.run("INSERT INTO reports(user,trip,minutes,reason,at) VALUES(?,?,?,?,?)", user["id"], t.id, minutes, reason, now)
        held.append([now, minutes * MIN, reason])
        self.engine.views.clear()
        v = self.engine.view(t, now)
        told = set()
        for f in self.rows("SELECT * FROM follows WHERE trip=?", t.id):
            k = t.stops.index(f["stop"])
            if not v["passed"][k]:
                late = (v["etas"][k] - t.sched[k][0]) / MIN
                self.delay_note(f["user"], t, f["stop"], max(late, 1), v)
                self.run("UPDATE follows SET told=? WHERE user=? AND trip=? AND stop=?", max(0, late), f["user"], t.id, f["stop"])
                told.add(f["user"])
        return len(told)

    def drive_clear(self, user):
        """The road is clear again: drop what is left of the reported delay."""
        cur = self.drive_of(user["id"])
        if not cur:
            raise Problem("Start a trip first.", 409)
        now = self.now()
        end = 0.0
        for r in self.rows("SELECT * FROM reports WHERE trip=? ORDER BY at", cur["trip"]):
            begin = max(r["at"], end)
            end = begin + r["minutes"] * MIN
            if end <= now:
                continue
            left = max(0.0, now - begin)
            end = begin + left
            for h in self.engine.holds[r["trip"]]:
                if h[0] == r["at"]:
                    h[1] = left
            self.run("UPDATE reports SET minutes=? WHERE id=?", left / MIN, r["id"])
        self.engine.views.clear()

    def drive_end(self, user):
        cur = self.drive_of(user["id"])
        if cur:
            self.run("UPDATE drives SET ended=? WHERE trip=?", self.now(), cur["trip"])
            if cur["trip"] in self.engine.gps:
                self.engine.gps[cur["trip"]]["ended"] = True
                self.engine.views.clear()


def text(d, key, most):
    v = d.get(key)
    return " ".join(str(v if v is not None else "").split())[:most]


def num(d, key, low, high, default=None):
    try:
        v = float(d.get(key, default))
    except (TypeError, ValueError):
        raise Problem("Something is missing in that request.")
    if not low <= v <= high:
        raise Problem("Something is out of range in that request.")
    return v


def stop_id(d, key, default=None):
    v = d.get(key, default)
    if v in (None, "") and default is None:
        return None
    return int(num({key: v}, key, 0, len(STOPS) - 1))


def clock(t):
    return time.strftime("%I:%M %p", time.gmtime(t + transit.IST)).lstrip("0").lower()


def bus_name(t):
    return "%s to %s" % (t.line["code"], STOPS[t.stops[-1]][0])


class Handler(BaseHTTPRequestHandler):
    app = None
    secure = False
    timeout = 20
    server_version = "BusBuddy"
    sys_version = ""

    def log_message(self, *a):
        pass

    def reply(self, status, body, kind="application/json", extra=()):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Cache-Control", "no-store" if kind == "application/json" else "no-cache")
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def token(self):
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie", ""))
        except Exception:
            return None
        return c["bb"].value if "bb" in c else None

    def cookie(self, token, days=None):
        s = "bb=%s; Path=/; HttpOnly; SameSite=Lax" % token
        if days is not None:
            s += "; Max-Age=%d" % (days * 86400)
        return ("Set-Cookie", s + ("; Secure" if self.secure else ""))

    def handle_safely(self, work):
        try:
            status, body, extra = work()
        except Problem as e:
            status, body, extra = e.status, {"error": str(e)}, ()
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            return
        except Exception:
            import traceback
            traceback.print_exc()
            status, body, extra = 500, {"error": "Something went wrong on the server."}, ()
        try:
            self.reply(status, body, extra=extra)
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            pass

    def do_GET(self):
        url = urlparse(self.path)
        if url.path.startswith("/api/"):
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            return self.handle_safely(lambda: (200, self.get(url.path[5:], q), ()))
        path = os.path.realpath(os.path.join(PUBLIC, url.path.lstrip("/") or "index.html"))
        if not path.startswith(os.path.realpath(PUBLIC) + os.sep) or not os.path.isfile(path):
            return self.reply(404, b"Not found", "text/plain")
        with open(path, "rb") as f:
            data = f.read()
        kind = KINDS.get(os.path.splitext(path)[1], "application/octet-stream")
        try:
            self.reply(200, data, kind)
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            pass

    def get(self, name, q):
        a = self.app
        with a.lock:
            u = a.user_for(self.token())
            if name == "init":
                return a.init(u)
            if name == "live":
                return a.live(u, int(num(q, "since", -1, 1e12, -1)))
            if name == "board":
                return {"board": a.board(stop_id(q, "stop", 1), a.now())}
            if name == "near":
                return {"near": a.near(num(q, "lat", -90, 90), num(q, "lon", -180, 180), a.now())}
            if name == "trip":
                return a.trip_page(u, q.get("id"), stop_id(q, "stop"), stop_id(q, "dest"))
            if name == "plan":
                return a.plan(stop_id(q, "from", -1), stop_id(q, "to", -1), num(q, "walk", 0, 60, 5), num(q, "after", 0, 720, 0))
            if name == "alerts":
                uid = u["id"] if u else 0
                mine = []
                for r in a.rows("SELECT * FROM alerts WHERE user=? AND state='active' ORDER BY id DESC", uid):
                    t = a.engine.trip(r["trip"])
                    v = a.engine.view(t, a.now())
                    mine.append({**dict(r), "line": t.line["code"], "to": t.stops[-1], "eta": v["etas"][t.stops.index(r["stop"])]})
                return {"alerts": mine, "notes": [dict(r) for r in a.rows("SELECT * FROM notes WHERE user=? ORDER BY id DESC LIMIT 40", uid)]}
            if name == "driver":
                self.driver(u)
                code = q.get("line") if q.get("line") in LINE else LINES[0]["code"]
                return a.driver_page(u, code, 1 if q.get("dir") == "1" else 0)
        raise Problem("Not found.", 404)

    @staticmethod
    def driver(u):
        if not u or u["role"] != "driver":
            raise Problem("Log in with a driver account to do that.", 403)

    def do_POST(self):
        self.handle_safely(self.post)

    def post(self):
        # Only this site's own pages may post: JSON body and a matching Origin.
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host"):
            raise Problem("Blocked: request came from another site.", 403)
        if "application/json" not in self.headers.get("Content-Type", ""):
            raise Problem("Send JSON.", 415)
        try:
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 <= size <= 20000:
                raise Problem("That request is too big.", 413)
            d = json.loads(self.rfile.read(size) or b"{}")
        except ValueError:
            raise Problem("Send JSON.")
        if not isinstance(d, dict):
            raise Problem("Send JSON.")
        name, a = urlparse(self.path).path[5:], self.app
        u = a.user_for(self.token())

        # Passwords are hashed outside the lock: it is slow on purpose.
        if name in ("register", "login"):
            uid = a.register(u, d) if name == "register" else a.login(u, d)
            keep = bool(d.get("remember"))
            if self.token():
                a.run("DELETE FROM sessions WHERE token=?", hashlib.sha256(self.token().encode()).hexdigest())
            token = a.new_session(uid, 30 if keep else 1)
            return 200, {"user": a.me(a.one("SELECT * FROM users WHERE id=?", uid))}, [self.cookie(token, 30 if keep else None)]

        extra = []
        with a.lock:
            if name == "logout":
                if self.token():
                    a.run("DELETE FROM sessions WHERE token=?", hashlib.sha256(self.token().encode()).hexdigest())
                return 200, {}, [self.cookie("", 0)]
            if name == "speed":
                if self.client_address[0] not in ("127.0.0.1", "::1") and not (u and u["role"] == "driver"):
                    raise Problem("Only the computer running Bus Buddy, or a driver, can change the clock.", 403)
                a.set_speed(int(num(d, "speed", 1, 100)))
                return 200, {"clock": a.clock()}, extra
            if name.startswith("driver/"):
                self.driver(u)
                out = {}
                if name == "driver/start":
                    a.drive_start(u, d.get("trip"), d.get("mode"))
                elif name == "driver/gps":
                    a.drive_gps(u, num(d, "lat", -90, 90), num(d, "lon", -180, 180))
                elif name == "driver/report":
                    out["told"] = a.drive_report(u, num(d, "minutes", 1, 60), d.get("reason"))
                elif name == "driver/clear":
                    a.drive_clear(u)
                elif name == "driver/end":
                    a.drive_end(u)
                else:
                    raise Problem("Not found.", 404)
                return 200, out, extra
            if name == "contact":
                if not u or u["role"] == "guest":
                    raise Problem("Log in to save a trusted contact.", 401)
                phone = re.sub(r"[^\d+]", "", text(d, "phone", 30))
                if phone and not re.fullmatch(r"\+?\d{3,15}", phone):
                    raise Problem("Enter a valid phone number.")
                a.run("UPDATE users SET contact_name=?,contact_phone=? WHERE id=?", text(d, "name", 60), phone, u["id"])
                return 200, {"user": a.me(a.one("SELECT * FROM users WHERE id=?", u["id"]))}, extra
            if name not in ("alert", "alert/cancel", "follow", "crowd", "rate", "seen", "journey"):
                raise Problem("Not found.", 404)

            if not u:           # riders can use alerts without an account
                uid = a.new_guest()
                extra.append(self.cookie(a.new_session(uid, 30), 30))
            else:
                uid = u["id"]
            now = a.now()
            if name == "alert":
                a.add_alert(uid, d.get("trip"), stop_id(d, "stop", -1), d.get("kind"), int(num(d, "minutes", 1, 60)))
            elif name == "alert/cancel":
                a.run("UPDATE alerts SET state='cancelled' WHERE id=? AND user=? AND state='active'", int(num(d, "id", 0, 1e15)), uid)
            elif name == "follow":
                a.follow(uid, d.get("trip"), stop_id(d, "stop", -1), bool(d.get("on")))
            elif name == "seen":
                a.run("UPDATE notes SET seen=1 WHERE user=?", uid)
            elif name == "crowd":
                t = a.need_trip(d.get("trip"))
                if a.engine.view(t, now)["state"] != "running":
                    raise Problem("You can report this once the bus is running.", 409)
                a.run("REPLACE INTO crowd VALUES(?,?,?,?)", uid, t.id, int(num(d, "level", 0, 2)), now)
            elif name == "rate":
                t = a.need_trip(d.get("trip"))
                a.run("REPLACE INTO ratings VALUES(?,?,?,?,?,?)", uid, t.id, t.line["code"], int(num(d, "stars", 1, 5)), text(d, "comment", 400), now)
            elif name == "journey":
                return 200, {"set": self.journey(uid, d.get("legs"))}, extra
        return 200, {}, extra

    def journey(self, uid, legs):
        """One tap: arrival, delay and get-off alerts for every bus in a plan."""
        a, done = self.app, 0
        if not isinstance(legs, list) or not 1 <= len(legs) <= 3:
            raise Problem("That journey is not valid.")
        for l in legs:
            if not isinstance(l, dict):
                raise Problem("That journey is not valid.")
            on, off = stop_id(l, "from_stop", -1), stop_id(l, "to_stop", -1)
            t = a.need_trip(l.get("trip"))
            if on not in t.stops or off not in t.stops:
                raise Problem("That journey is not valid.")
            a.follow(uid, t.id, on, True)
            for kind, stop, options in (("arrive", on, (5, 2)), ("getoff", off, (3, 1))):
                for minutes in options:
                    try:
                        a.add_alert(uid, t.id, stop, kind, minutes)
                        done += 1
                        break
                    except Problem:
                        continue
        return done


def alert_loop(app):
    while True:
        time.sleep(1)
        try:
            with app.lock:
                app.tick()
        except Exception:
            import traceback
            traceback.print_exc()


def fetch_roads(app):
    """Ask the public OSRM service for real road shapes once and keep them in data/roads.json.

    Without internet the lines on the map stay straight; everything else still works.
    """
    eng = app.engine
    want = sorted({(min(a, b), max(a, b)) for l in LINES for a, b in zip(l["stops"], l["stops"][1:])})
    roads = dict(eng.roads)
    for a, b in want:
        key = "%d-%d" % (a, b)
        if key in roads:
            continue
        # Ask in both directions and keep the shorter: divided roads can force a long U-turn one way.
        both = []
        for p, q in ((a, b), (b, a)):
            url = "https://router.project-osrm.org/route/v1/driving/%f,%f;%f,%f?overview=simplified&geometries=geojson" % (
                STOPS[p][2], STOPS[p][1], STOPS[q][2], STOPS[q][1])
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "BusBuddyPrototype/1.0"})
                with urllib.request.urlopen(req, timeout=12) as r:
                    route = json.load(r)["routes"][0]
            except Exception:
                break
            pts = [[round(y, 5), round(x, 5)] for x, y in route["geometry"]["coordinates"]]
            both.append((route["distance"], pts if p == a else pts[::-1]))
            time.sleep(1.1)
        if len(both) < 2:
            break
        roads[key] = [list(STOPS[a][1:])] + min(both)[1] + [list(STOPS[b][1:])]
    if len(roads) > len(eng.roads):
        path = os.path.join(transit.HERE, "data", "roads.json")
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            json.dump(roads, f, separators=(",", ":"))
        os.replace(path + ".tmp", path)
        with app.lock:
            eng.load_roads()


def lan_address():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))     # sends nothing; finds this computer's Wi-Fi address
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def make_certificate(address):
    """Phones only share GPS with https pages, so make a private certificate for this address."""
    cert, key, conf = (os.path.join(DATA, "phone-%s.%s" % (address, x)) for x in ("crt", "key", "cnf"))
    if not (os.path.exists(cert) and os.path.exists(key)):
        with open(conf, "w") as f:
            f.write("[req]\ndistinguished_name=d\nx509_extensions=e\nprompt=no\n[d]\nCN=Bus Buddy prototype\n"
                    "[e]\nsubjectAltName=IP:%s,IP:127.0.0.1,DNS:localhost\nextendedKeyUsage=serverAuth\n" % address)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "90",
                        "-keyout", key, "-out", cert, "-config", conf], check=True, capture_output=True)
        os.chmod(key, 0o600)
    return cert, key


class Server(ThreadingHTTPServer):
    daemon_threads = True
    tls = None

    def finish_request(self, request, client_address):
        # The TLS handshake runs in the request's own thread, so one slow phone can't block the rest.
        if self.tls:
            request.settimeout(20)
            try:
                request = self.tls.wrap_socket(request, server_side=True)
            except (OSError, ssl.SSLError):
                return
        try:
            super().finish_request(request, client_address)
        finally:
            if self.tls:
                self.shutdown_request(request)

    def handle_error(self, request, client_address):
        pass


def serve(app, host, port, tls=None):
    handler = type("BoundHandler", (Handler,), {"app": app, "secure": bool(tls)})
    for p in range(port, port + 20):
        try:
            s = Server((host, p), handler)
            break
        except OSError:
            continue
    else:
        sys.exit("No free port near %d. Close other programs and try again." % port)
    s.tls = tls
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return s.server_address[1]


def main():
    ap = argparse.ArgumentParser(description="Bus Buddy prototype")
    ap.add_argument("--phone", action="store_true", help="let phones on the same Wi-Fi open the app")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--no-roads", action="store_true", help="do not download road shapes")
    ap.add_argument("--reset-password", metavar="EMAIL")
    o = ap.parse_args()
    if sys.version_info < (3, 9):
        sys.exit("Bus Buddy needs Python 3.9 or newer.")
    app = App()
    if o.reset_password:
        u = app.one("SELECT id FROM users WHERE email=?", o.reset_password.strip().lower())
        if not u:
            sys.exit("No account with that email.")
        new = getpass.getpass("New password (at least 8 characters): ")
        if len(new) < 8:
            sys.exit("Too short. Nothing changed.")
        app.run("UPDATE users SET pass=? WHERE id=?", hash_password(new), u["id"])
        app.run("DELETE FROM sessions WHERE user=?", u["id"])
        print("Password changed.")
        return
    threading.Thread(target=alert_loop, args=(app,), daemon=True).start()
    if not o.no_roads:
        threading.Thread(target=fetch_roads, args=(app,), daemon=True).start()
    url = "http://localhost:%d" % serve(app, "0.0.0.0", o.port)
    print("\n  Bus Buddy is running.\n\n  On this computer:  %s" % url)
    if o.phone:
        address = lan_address()
        try:
            cert, key = make_certificate(address)
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(cert, key)
            print("  On a phone:        https://%s:%d" % (address, serve(app, "0.0.0.0", 8443, tls)))
            print("                     (same Wi-Fi; the phone warns about the certificate, choose to continue)")
        except (OSError, subprocess.CalledProcessError, ssl.SSLError) as e:
            print("  Phone access could not start: %s" % e)
    print("\n  Keep this window open. Press Control+C to stop.\n", flush=True)
    if not o.no_browser:
        webbrowser.open(url)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        print("\n  Stopped.")


if __name__ == "__main__":
    main()
