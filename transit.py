"""Bus Buddy transit engine: lines, timetable, bus positions, ETAs and the journey planner.

Buses here are SIMULATED unless a driver shares a phone's GPS (see set_gps).
Everything a rider sees (map position, ETA, delay, alerts, planner) comes from
the one calculation in Engine.view(), so the parts can never disagree.
All times are seconds since 1970 (UTC). Coimbatore time is a fixed UTC+5:30.
"""
import calendar
import json
import math
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
IST = 19800
MIN = 60.0

STOPS = [
    ("Coimbatore", 11.0017, 76.9663), ("Gandhipuram", 11.0168, 76.9674), ("Ukkadam", 10.9906, 76.9617),
    ("Neelambur", 11.0620, 77.0850), ("Singanallur", 10.9976, 77.0270), ("Saravanampatti", 11.0780, 76.9970),
    ("Mettupalayam", 11.2990, 76.9380), ("Pollachi", 10.6609, 77.0048), ("Tiruppur", 11.1085, 77.3411),
    ("Avinashi", 11.1930, 77.2680), ("Palakkad", 10.7867, 76.6548), ("Ooty", 11.4102, 76.6950),
    ("Annur", 11.2300, 77.1070), ("Sulur", 11.0270, 77.1290), ("Perur", 10.9760, 76.9150),
    ("Erode", 11.3410, 77.7172), ("Udumalpet", 10.5860, 77.2470), ("Karamadai", 11.2432, 76.9606),
    ("Saibaba Colony", 11.0270, 76.9470), ("Thudiyalur", 11.0780, 76.9335), ("Peelamedu", 11.0240, 77.0050),
    ("Hopes College", 11.0255, 77.0215), ("Coimbatore Airport", 11.0300, 77.0434), ("Ramanathapuram", 10.9990, 76.9870),
    ("Ganapathy", 11.0450, 76.9870), ("Kuniyamuthur", 10.9580, 76.9630), ("Madukkarai", 10.9110, 76.9600),
    ("Eachanari", 10.9270, 76.9760), ("Kinathukadavu", 10.8140, 77.0140),
]

# color is for the dark look, bright for the bright one. headway = minutes between buses. Each value divides 24 hours exactly.
# The B1..B7 codes are Bus Buddy's own; they are not official route numbers.
LINES = [
    {"code": "B1", "name": "Nilgiri Line", "color": "#00ffa3", "bright": "#00804f", "stops": [2, 0, 1, 18, 19, 17, 6, 11], "headway": 30},
    {"code": "B2", "name": "Tiruppur Line", "color": "#5aa9ff", "bright": "#1f63d8", "stops": [1, 20, 21, 22, 3, 9, 8, 15], "headway": 30},
    {"code": "B3", "name": "Pollachi Line", "color": "#ffb020", "bright": "#b35900", "stops": [1, 0, 2, 27, 28, 7, 16], "headway": 20},
    {"code": "B4", "name": "Saravanampatti Line", "color": "#b388ff", "bright": "#7a45e5", "stops": [1, 24, 5, 12], "headway": 15},
    {"code": "B5", "name": "Palakkad Line", "color": "#ff6b81", "bright": "#d42a4a", "stops": [1, 0, 2, 25, 26, 10], "headway": 20},
    {"code": "B6", "name": "Trichy Road Line", "color": "#00e5ff", "bright": "#007a94", "stops": [0, 23, 4, 13, 12], "headway": 15},
    {"code": "B7", "name": "Perur Line", "color": "#ff7ac6", "bright": "#c2307f", "stops": [1, 0, 14], "headway": 12},
]
LINE = {l["code"]: l for l in LINES}

DWELL = 25.0            # seconds a bus waits at a stop
CHANGE = 3 * MIN        # time allowed to change buses
PADDING = 1.04          # a little slack in the timetable
CROWD = ["Seats available", "Standing room", "Very full"]


def seeded(*parts):
    """A repeatable number from 0 to 1 for the given text (FNV-1a with a final mix)."""
    h = 2166136261
    for ch in "|".join(str(p) for p in parts):
        h = ((h ^ ord(ch)) * 16777619) & 0xFFFFFFFF
    h ^= h >> 15
    h = (h * 2246822519) & 0xFFFFFFFF
    h ^= h >> 13
    h = (h * 3266489917) & 0xFFFFFFFF
    h ^= h >> 16
    return h / 4294967296.0


def km_between(a, b):
    k = math.pi / 180
    x = (b[1] - a[1]) * k * math.cos((a[0] + b[0]) * k / 2)
    y = (b[0] - a[0]) * k
    return 6371 * math.hypot(x, y)


def stop_pos(i):
    return (STOPS[i][1], STOPS[i][2])


def traffic(t):
    """How much longer a road takes at this time of day (1.0 = empty road)."""
    h = ((t + IST) % 86400) / 3600.0
    return 1.0 + 0.42 * math.exp(-((h - 9.0) / 1.2) ** 2) + 0.48 * math.exp(-((h - 18.2) / 1.5) ** 2) \
        + (0.08 if 10 <= h < 17 else 0)


def traffic_word(t):
    f = traffic(t)
    return "Heavy" if f > 1.3 else "Moderate" if f > 1.07 else "Light"


def drive(free, now, share=1.0):
    """Seconds to drive a stretch that takes `free` seconds on an empty road, leaving at `now`.

    Traffic hits short city stretches fully and long highway stretches less.
    """
    weight = 1.0 if free <= 22 * MIN else 0.45
    return free * (1 + (traffic(now) - 1) * weight * share)


class Trip:
    __slots__ = ("id", "line", "dir", "start", "stops", "free", "sched", "real", "incident")


GPS_QUIET = 60


class Engine:
    def __init__(self):
        self.holds = {}      # trip id -> list of [start, seconds, reason]
        self.gps = {}        # trip id -> {"lat","lon","at","prog","passed":{index: time},"ended":bool}
        self.trips = {}
        self.views = {}
        self.roads = {}
        self.roads_version = 0
        self.shape_cache = {}
        self.max_run = {}
        self.load_roads()

    # ---- road shapes ---------------------------------------------------
    def load_roads(self):
        try:
            with open(os.path.join(HERE, "data", "roads.json"), encoding="utf-8") as f:
                self.roads = json.load(f)
        except (OSError, ValueError):
            self.roads = {}
        self.shape_cache, self.views, self.trips = {}, {}, {}
        self.roads_version = len(self.roads)
        for l in LINES:
            free = sum(self.free_minutes(a, b) for a, b in zip(l["stops"], l["stops"][1:])) * MIN
            self.max_run[l["code"]] = free * 1.7 + 45 * MIN

    def free_minutes(self, a, b):
        """Minutes from stop a to stop b on an empty road."""
        known = "%d-%d" % (min(a, b), max(a, b)) in self.roads
        km = max(0.8, self.shape(a, b)[1][-1] if known else km_between(stop_pos(a), stop_pos(b)) * 1.3)
        return max(2.0, km / (24 if km < 8 else 38) * 60)

    def shape(self, a, b):
        """Points along the road from stop a to stop b with the running distance."""
        key = (a, b)
        if key not in self.shape_cache:
            lo, hi = min(a, b), max(a, b)
            pts = self.roads.get("%d-%d" % (lo, hi)) or [stop_pos(lo), stop_pos(hi)]
            pts = [tuple(p) for p in (pts if a == lo else pts[::-1])]
            run = [0.0]
            for p, q in zip(pts, pts[1:]):
                run.append(run[-1] + km_between(p, q))
            self.shape_cache[key] = (pts, run)
        return self.shape_cache[key]

    def point(self, a, b, f):
        pts, run = self.shape(a, b)
        want = run[-1] * min(1.0, max(0.0, f))
        for i in range(1, len(pts)):
            if run[i] >= want:
                d = run[i] - run[i - 1]
                g = (want - run[i - 1]) / d if d else 0
                p, q = pts[i - 1], pts[i]
                return (p[0] + (q[0] - p[0]) * g, p[1] + (q[1] - p[1]) * g)
        return pts[-1]

    # ---- timetable -----------------------------------------------------
    def make_id(self, code, d, start):
        return "%s-%d-%s" % (code, d, time.strftime("%Y%m%d%H%M", time.gmtime(start + IST)))

    def trip(self, tid):
        """Build a trip from its id, or return None if the timetable has no such trip."""
        if tid in self.trips:
            return self.trips[tid]
        try:
            code, d, stamp = str(tid).split("-")
            line, d = LINE[code], int(d)
            if d not in (0, 1) or len(stamp) != 12 or not stamp.isdigit():
                return None
            p = time.strptime(stamp, "%Y%m%d%H%M")
            start = calendar.timegm(p) - IST
        except (ValueError, KeyError, OverflowError):
            return None
        step = line["headway"] * MIN
        if (start + IST) % step != self.offset(line, d) or self.make_id(code, d, start) != tid:
            return None
        t = Trip()
        t.id, t.line, t.dir, t.start = tid, line, d, float(start)
        t.stops = line["stops"] if d == 0 else line["stops"][::-1]
        t.free = [self.free_minutes(a, b) * MIN for a, b in zip(t.stops, t.stops[1:])]
        # Published timetable: (arrive, leave) for each stop, on whole minutes.
        now, t.sched = t.start, [(t.start, t.start)]
        for s in t.free:
            arr = round((now + drive(s, now, 0.6) * PADDING) / MIN) * MIN
            now = arr + 30
            t.sched.append((arr, now))
        # What the simulated bus really does: traffic, small variations, sometimes an incident.
        n = len(t.free)
        t.incident = None
        if seeded(tid, "incident") < 0.34:
            seg = int(seeded(tid, "where") * n)
            why = ["Heavy traffic", "Road work", "Crowded stops", "Slow signals"][int(seeded(tid, "why") * 4)]
            t.incident = (seg, (5 + 11 * seeded(tid, "size")) * MIN, why)
        now, t.real = t.start, [(t.start, t.start)]
        for i, s in enumerate(t.free):
            extra = t.incident[1] if t.incident and t.incident[0] == i else 0
            arr = now + drive(s, now) * (0.95 + 0.1 * seeded(tid, i)) + extra
            now = max(arr + DWELL, t.sched[i + 1][1])
            t.real.append((arr, now))
        if len(self.trips) > 6000:
            self.trips.clear()
        self.trips[tid] = t
        return t

    @staticmethod
    def offset(line, d):
        return (line["headway"] // 2) * MIN if d else 0

    def between(self, t0, t1, code=None, d=None):
        """All trips that leave their first stop between t0 and t1."""
        for line in LINES:
            if code and line["code"] != code:
                continue
            step = line["headway"] * MIN
            for dd in (0, 1):
                if d is not None and d != dd:
                    continue
                off = self.offset(line, dd)
                k = math.ceil((t0 + IST - off) / step)
                while k * step + off - IST <= t1:
                    yield self.trip(self.make_id(line["code"], dd, k * step + off - IST))
                    k += 1

    def relevant(self, now, ahead, code=None):
        """Trips running now or leaving within `ahead` seconds."""
        for line in LINES:
            if code and line["code"] != code:
                continue
            for t in self.between(now - self.max_run[line["code"]] - self.held(line["code"]), now + ahead, line["code"]):
                yield t

    def held(self, code):
        return max([sum(h[1] for h in hs) for tid, hs in self.holds.items() if tid.startswith(code + "-")] or [0])

    # ---- live state ----------------------------------------------------
    def view(self, t, now):
        """Where a trip is at `now` and when it will reach each stop.

        Returns state ("waiting", "running", "done"), i = last stop reached, f = how far
        to the next one, etas (one per stop; the real time for stops already passed),
        passed (bools), delay in seconds, pos, and a reason when it is late.
        """
        key = (t.id, now)
        if key in self.views:
            return self.views[key]
        if len(self.views) > 4000:
            self.views.clear()
        g = self.gps.get(t.id)
        v = self._gps_view(t, g, now) if g else self._sim_view(t, now)
        v["stale"] = bool(g and v["state"] == "running" and now - g["at"] > GPS_QUIET)
        n = len(t.stops)
        nxt = min(n - 1, v["i"] + 1) if v["state"] != "waiting" else 0
        v["next"] = nxt
        v["delay"] = v["etas"][nxt] - t.sched[nxt][0]
        if v["delay"] < 0 and v["state"] == "waiting":
            v["delay"] = 0
        self.views[key] = v
        return v

    def _sim_view(self, t, now):
        # Driver-reported delays freeze the bus. `lost` = frozen seconds so far, `left` = still to come.
        lost, left, reason, end = 0.0, 0.0, None, 0.0
        for start, secs, why in sorted(self.holds.get(t.id, [])):
            begin = max(start, end)
            end = begin + secs
            if begin <= now:
                lost += min(now, end) - begin
                left += max(0.0, end - now)
                reason = why
        te = now - lost
        n = len(t.stops)
        passed = [te >= arr for arr, _ in t.real]
        i = max([k for k in range(n) if passed[k]] or [0])
        # A stop passed before a later hold keeps its real clock time.
        etas = [self._clock(t, t.real[k][0]) if passed[k] else 0.0 for k in range(n)]
        if te < t.start:
            state, f, clock = "waiting", 0.0, t.start + left
            etas[0] = clock
            passed = [False] * n
        elif i == n - 1:
            state, f, clock = "done", 0.0, now
        else:
            state = "running"
            arr, dep = t.real[i]
            f = 0.0 if te <= dep else (te - dep) / (t.real[i + 1][0] - dep)
            clock = now + left
            if te <= dep:
                clock = max(clock, t.sched[i][1])
        self._predict(t, etas, i, f, clock, state)
        pos = stop_pos(t.stops[i]) if state != "running" or f == 0 else self.point(t.stops[i], t.stops[i + 1], f)
        if not reason and t.incident and (i, f > 0.05) >= (t.incident[0], True):
            reason = t.incident[2]
        return {"state": state, "i": i, "f": f, "etas": etas, "passed": passed, "pos": pos,
                "reason": reason, "source": "simulated", "seen": now, "held": left > 0}

    def _clock(self, t, moment):
        """Convert a time on the undisturbed timeline to the clock time after holds."""
        shift, end = 0.0, 0.0
        for start, secs, _ in sorted(self.holds.get(t.id, [])):
            begin = max(start, end)
            end = begin + secs
            if begin - shift <= moment:
                shift += secs
        return moment + shift

    def _predict(self, t, etas, i, f, clock, state):
        """Fill in ETAs after stop i from the bus position and the traffic for that hour."""
        if state == "done":
            return
        now = clock
        for k in range(i, len(t.free)):
            part = (1 - f) if k == i else 1.0
            now += drive(t.free[k], now) * part
            etas[k + 1] = now
            now = max(now + DWELL, t.sched[k + 1][1])

    def _gps_view(self, t, g, now):
        n = len(t.stops)
        i, f = int(g["prog"]), g["prog"] - int(g["prog"])
        done = g.get("ended") or i >= n - 1
        etas = [g["passed"].get(k, t.sched[k][0]) for k in range(n)]
        left, end = 0.0, 0.0        # what remains of a delay the driver reported
        for start, secs, _ in sorted(self.holds.get(t.id, [])):
            end = max(start, end) + secs
            left = max(0.0, end - now)
        self._predict(t, etas, i, f, max(g["at"], now + left if left else 0), "done" if done else "running")
        etas = [e if k <= i else max(e, now) for k, e in enumerate(etas)]
        return {"state": "done" if done else "running", "i": min(i, n - 1), "f": f, "etas": etas,
                "passed": [k <= i for k in range(n)], "pos": (g["lat"], g["lon"]), "held": left > 0,
                "reason": (self.holds.get(t.id) or [[0, 0, None]])[-1][2], "source": "gps", "seen": g["at"]}

    def set_gps(self, tid, lat, lon, now):
        """Place a real phone location on the trip's road. Returns km away from the route."""
        t = self.trip(tid)
        best = (1e9, 0.0)
        for i, (a, b) in enumerate(zip(t.stops, t.stops[1:])):
            pts, run = self.shape(a, b)
            for j in range(1, len(pts)):
                p, q = pts[j - 1], pts[j]
                kx = math.cos(p[0] * math.pi / 180)
                dx, dy = (q[1] - p[1]) * kx, q[0] - p[0]
                L2 = dx * dx + dy * dy
                u = 0 if not L2 else min(1, max(0, (((lon - p[1]) * kx) * dx + (lat - p[0]) * dy) / L2))
                at = (p[0] + (q[0] - p[0]) * u, p[1] + (q[1] - p[1]) * u)
                d = km_between((lat, lon), at)
                if d < best[0]:
                    along = (run[j - 1] + (run[j] - run[j - 1]) * u) / (run[-1] or 1)
                    best = (d, i + min(along, 0.999))
        if best[0] > 3:
            return best[0]
        if km_between((lat, lon), stop_pos(t.stops[-1])) < 0.15:
            best = (best[0], len(t.stops) - 1.0)
        old = self.gps.get(tid)
        # A noisy fix just behind a stop must not un-pass that stop.
        if old and best[1] < old["prog"]:
            if old["prog"] - best[1] > 0.5:
                return None
            best = (best[0], old["prog"])
            lat, lon = old["lat"], old["lon"]
        seen = dict(old["passed"]) if old else {}
        for k in range(int(best[1]) + 1):
            seen.setdefault(k, now)
        self.gps[tid] = {"lat": lat, "lon": lon, "at": now, "prog": best[1], "passed": seen, "ended": False}
        self.views.clear()
        return best[0]

    def crowd(self, t, i):
        """Estimated crowd level 0..2 (time of day + a seeded variation)."""
        hump = math.sin(math.pi * (i + 0.7) / len(t.stops))
        x = 0.14 + 0.55 * seeded(t.id, "crowd") * (0.5 + hump / 2) + (traffic(t.start) - 1) * 0.75
        return 0 if x < 0.38 else 1 if x < 0.6 else 2

    # ---- journey planner -------------------------------------------------
    def plan(self, a, b, leave, now, limit=4, rides=3, only_better_than=None):
        """Best journeys from a to b, using live ETAs and up to rides-1 changes."""
        pool = []
        for t in self.relevant(now, (leave - now) + 9 * 3600):
            v = self.view(t, now)
            if not v["stale"] and v["state"] != "done" and v["etas"][-1] > leave:
                pool.append((t, v))
        found, at = [], leave
        for _ in range(limit + 2):
            got = self._search(pool, a, b, at, rides)
            if not got:
                break
            found += got
            at = min(j["legs"][0]["leave"] for j in got) + 1
        out = []
        for j in found:
            worse = any(k is not j and k["leave"] >= j["leave"] and k["arrive"] <= j["arrive"] and
                        k["changes"] <= j["changes"] and
                        (k["leave"], -k["arrive"], -k["changes"]) != (j["leave"], -j["arrive"], -j["changes"])
                        for k in found)
            sig = [(l["trip"], l["on"], l["off"]) for l in j["legs"]]
            if not worse and all(sig != s for s, _ in out):
                out.append((sig, j))
        out = sorted((j for _, j in out), key=lambda j: (j["arrive"], j["changes"], -j["leave"]))
        return out[:limit]

    def _search(self, pool, a, b, leave, rides):
        INF = float("inf")
        ready = {a: (leave, None)}      # stop -> (time, linked list of legs)
        results, best_b = [], INF
        for r in range(rides):
            new = dict(ready)
            for t, v in pool:
                on = None
                for k, s in enumerate(t.stops):
                    eta = v["etas"][k]
                    if on is not None and eta < new.get(s, (INF,))[0]:
                        new[s] = (eta, (on[1], (t, on[0], k)))
                    if v["passed"][k]:
                        continue
                    if s in ready:
                        when, legs = ready[s]
                        same = legs and legs[1][0].line is t.line and legs[1][0].dir == t.dir
                        need = when + (CHANGE if legs else 0)
                        # Later stops are kept if already on board: same bus either way.
                        if on is None and not same and eta >= need:
                            on = (k, legs)
            ready = new
            if b in ready and ready[b][0] < best_b and ready[b][1]:
                best_b = ready[b][0]
                results.append(self._journey(ready[b][1], pool))
        return results

    def _journey(self, chain, pool):
        legs = []
        while chain:
            prev, (t, on, off) = chain
            legs.append((t, on, off))
            chain = prev
        views = {t.id: v for t, v in pool}
        out = []
        for t, on, off in reversed(legs):
            v = views[t.id]
            out.append({"trip": t.id, "line": t.line["code"], "to": t.stops[-1], "on": on, "off": off,
                        "from_stop": t.stops[on], "to_stop": t.stops[off], "stops": t.stops[on:off + 1],
                        "leave": v["etas"][on], "arrive": v["etas"][off],
                        "delay": v["etas"][on] - t.sched[on][0], "crowd": self.crowd(t, on)})
        return {"legs": out, "leave": out[0]["leave"], "arrive": out[-1]["arrive"], "changes": len(out) - 1}
