"""Checks for the Bus Buddy backend. Run: python3 tests.py"""
import http.client
import json
import os
import tempfile
import unittest

os.environ["BUSBUDDY_DATA"] = tempfile.mkdtemp()
import server
import transit

DAY = 1798000000 // 86400 * 86400 - transit.IST
HOURS = (3, 8.5, 13, 18.2)


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.e = transit.Engine()

    def test_every_pair_of_stops_has_a_route(self):
        now, n = DAY + 13 * 3600, len(transit.STOPS)
        for a in range(n):
            for b in range(n):
                if a == b:
                    continue
                got = self.e.plan(a, b, now, now, limit=2)
                self.assertTrue(got, (a, b))
                for j in got:
                    legs = j["legs"]
                    self.assertEqual((legs[0]["from_stop"], legs[-1]["to_stop"]), (a, b))
                    self.assertGreaterEqual(j["leave"], now)
                    for x, y in zip(legs, legs[1:]):
                        self.assertEqual(x["to_stop"], y["from_stop"])
                        self.assertGreaterEqual(y["leave"], x["arrive"] + transit.CHANGE)

    def test_map_position_and_eta_agree(self):
        """The bus is at a stop on the map when its ETA says so, and never drives impossibly fast."""
        for h in HOURS:
            now = DAY + h * 3600
            for t in list(self.e.relevant(now, 0)):
                v = self.e.view(t, now)
                if v["state"] != "running":
                    continue
                k = v["next"]
                self.assertGreaterEqual(v["etas"][k], now - 1)
                arr = t.real[k][0]
                self.assertLess(transit.km_between(self.e.view(t, arr + 1)["pos"], transit.stop_pos(t.stops[k])), 0.05)
                a, b = self.e.view(t, now)["pos"], self.e.view(t, now + 60)["pos"]
                self.assertLess(transit.km_between(a, b), 1.4)      # under 84 km/h

    def test_etas_are_in_order_and_close_to_what_happens(self):
        for h in HOURS:
            now, errors = DAY + h * 3600, []
            for t in list(self.e.relevant(now, 0)):
                v = self.e.view(t, now)
                if v["state"] == "running":
                    self.assertEqual(v["etas"], sorted(v["etas"]), t.id)
                    errors.append(abs(v["etas"][v["next"]] - t.real[v["next"]][0]) / 60)
            self.assertLess(sorted(errors)[len(errors) // 2], 3)

    def test_reported_delay_moves_every_later_eta(self):
        now = DAY + 13 * 3600
        t = next(t for t in self.e.relevant(now, 0) if self.e.view(t, now)["state"] == "running" and self.e.view(t, now)["f"] > 0.1)
        before = self.e.view(t, now)
        self.e.holds[t.id] = [[now, 1200.0, "Breakdown"]]
        self.e.views.clear()
        after = self.e.view(t, now)
        self.assertAlmostEqual(after["etas"][after["next"]] - before["etas"][before["next"]], 1200, delta=90)
        self.assertEqual(self.e.view(t, now + 600)["pos"], before["pos"])
        self.assertNotEqual(self.e.view(t, now + 1500)["pos"], before["pos"])

    def test_gps_places_the_bus_on_its_route(self):
        now = DAY + 13 * 3600
        t = next(iter(self.e.relevant(now, 0, "B4")))
        a, b = transit.stop_pos(t.stops[1]), transit.stop_pos(t.stops[2])
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        self.assertLess(self.e.set_gps(t.id, mid[0], mid[1], now), 3)
        v = self.e.view(t, now)
        self.assertEqual((v["i"], v["source"], v["passed"][:3]), (1, "gps", [True, True, False]))
        self.assertGreater(self.e.set_gps(t.id, 13.08, 80.27, now), 300)       # Chennai: refused
        self.assertEqual(self.e.view(t, now)["pos"], mid)


    def test_stale_location_recovers(self):
        now = DAY + 13 * 3600
        t = next(iter(self.e.relevant(now, 0, "B4")))
        point = transit.stop_pos(t.stops[0])
        self.e.set_gps(t.id, *point, now)
        self.assertFalse(self.e.view(t, now)["stale"])
        self.assertTrue(self.e.view(t, now + 65)["stale"])
        self.e.set_gps(t.id, *point, now + 70)
        self.assertFalse(self.e.view(t, now + 70)["stale"])

    def test_gps_cannot_reopen_passed_stops(self):
        now = DAY + 13 * 3600
        t = next(iter(self.e.relevant(now, 0, "B4")))
        self.e.set_gps(t.id, *transit.stop_pos(t.stops[2]), now)
        before = self.e.view(t, now)
        self.assertIsNone(self.e.set_gps(t.id, *transit.stop_pos(t.stops[0]), now+5))
        self.assertEqual(before["passed"], self.e.view(t, now+5)["passed"])

class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = server.App()
        cls.offset = 0
        cls.app.now = lambda: DAY + 13 * 3600 + cls.offset
        cls.port = server.serve(cls.app, "127.0.0.1", 18765)

    def call(self, path, body=None, cookie=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port)
        h = {"Cookie": cookie} if cookie else {}
        if body is not None:
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        c.request("GET" if body is None else "POST", "/api/" + path, None if body is None else json.dumps(body), h)
        r = c.getresponse()
        data = json.loads(r.read())
        return r.status, data, (r.getheader("Set-Cookie") or "").split(";")[0]

    def test_1_accounts(self):
        s, d, c = self.call("register", {"name": "Test <b>", "email": "a@b.co", "password": "longenough"})
        self.assertEqual((s, d["user"]["role"]), (200, "rider"))
        self.assertEqual(self.call("init", cookie=c)[1]["user"]["email"], "a@b.co")
        self.assertEqual(self.call("register", {"name": "x", "email": "A@b.co", "password": "longenough"})[0], 409)
        self.assertEqual(self.call("register", {"name": "x", "email": "z@b.co", "password": "short"})[0], 400)
        self.assertEqual(self.call("register", {"name": "x", "email": "d@b.co", "password": "longenough", "driver": True, "code": "no"})[0], 400)
        self.assertEqual(self.call("driver", cookie=c)[0], 403)
        self.assertEqual(self.call("driver/end", {}, c)[0], 403)
        self.call("logout", {}, c)
        self.assertIsNone(self.call("init", cookie=c)[1]["user"])
        for _ in range(8):
            self.assertEqual(self.call("login", {"email": "a@b.co", "password": "wrong"})[0], 401)
        self.assertEqual(self.call("login", {"email": "a@b.co", "password": "longenough"})[0], 429)
        self.assertNotIn("longenough", self.app.one("SELECT pass FROM users WHERE email='a@b.co'")["pass"])

    def test_2_other_sites_cannot_post(self):
        self.assertEqual(self.call("seen", {}, headers={"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.call("seen", {}, headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.call("trip?id=B1-0-209912310000")[0], 404)
        self.assertEqual(self.call("trip?id=%27--")[0], 404)

    def test_3_alerts_and_driver_reports(self):
        _, _, drv = self.call("login", {"email": "driver@demo.bus", "password": "busbuddy123"})
        trips = self.call("driver?line=B4&dir=0", cookie=drv)[1]["trips"]
        tid = next(t["trip"] for t in trips if t["state"] == "waiting")
        t = self.app.engine.trip(tid)
        stop, end = t.stops[1], t.stops[-1]
        s, _, rider = self.call("alert", {"trip": tid, "stop": stop, "kind": "arrive", "minutes": 5})
        self.assertEqual(s, 200)
        self.assertEqual(self.call("alert", {"trip": tid, "stop": end, "kind": "getoff", "minutes": 3}, rider)[0], 200)
        self.assertEqual(self.call("driver/start", {"trip": tid, "mode": "sim"}, drv)[0], 200)
        stops = self.call("driver", cookie=drv)[1]["trip"]["stops"]
        self.assertEqual((stops[1]["waiting"], stops[-1]["off"]), (1, 1))
        type(self).offset = t.start - (DAY + 13 * 3600) + 60
        self.assertEqual(self.call("driver/report", {"reason": "Breakdown", "minutes": 20}, drv)[1]["told"], 1)
        kinds = []
        for _ in range(400):                    # follow the whole trip in 15 second steps
            type(self).offset += 15
            with self.app.lock:
                self.app.tick()
        notes = self.call("alerts", cookie=rider)[1]
        kinds = [n["kind"] for n in notes["notes"]][::-1]
        self.assertEqual(kinds[0], "delay")
        self.assertIn("Breakdown", notes["notes"][-1]["body"])
        self.assertEqual([k for k in kinds if k != "delay" and k != "ok"], ["arrive", "here", "getoff"])
        self.assertEqual(notes["alerts"], [])
        self.assertIsNone(self.app.drive_of(self.app.one("SELECT id FROM users WHERE email='driver@demo.bus'")["id"]))

    def test_4_guest_alerts_move_to_the_account(self):
        b = self.call("board?stop=1")[1]["board"][0]["buses"][-1]
        _, _, guest = self.call("follow", {"trip": b["trip"], "stop": 1, "on": True})
        s, _, acc = self.call("login", {"email": "rider@demo.bus", "password": "busbuddy123"}, guest)
        self.assertTrue(self.call("trip?id=%s&stop=1" % b["trip"], cookie=acc)[1]["following"])

    def test_5_better_bus_really_is_better(self):
        found = 0
        for g in [g for s in range(29) for g in self.call("board?stop=%d" % s)[1]["board"]]:
            t = self.call("trip?id=%s" % g["buses"][0]["trip"])[1]
            if t["better"]:
                found += 1
                self.assertTrue(t["better"]["sooner"] >= 2 or t["better"]["roomier"])
                self.assertNotEqual(t["better"]["trip"], t["id"])
        self.assertGreater(found, 0)


if __name__ == "__main__":
    unittest.main()
