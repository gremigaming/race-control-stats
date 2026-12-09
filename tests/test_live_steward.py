import json
import os
import tempfile
import unittest

from live import steward


class FakeSession:
    def __init__(self, events, newest=400.0, finished=True):
        self.meta = {"uid": "00ab", "finished": finished, "started": "2026-11-30T19:00:00Z", "events": events,
                     "published": True, "finished_at": 0}
        self._newest = newest
        self.rec_path = "/nonexistent"

    def newest(self):
        return self._newest

    def is_race(self):
        return True

    def manifest(self):
        return {"uid": "00ab", "track": "Imola", "laps": 5, "started": self.meta["started"], "finished": True}


COLL = [{"code": "COLL", "t": 100.0, "a": 1, "b": 2}, {"code": "COLL", "t": 3.0, "a": 4, "b": 5}]


class StewardTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.s = FakeSession(COLL)
        self.by = lambda u: self.s if u == "00ab" else None

    def send(self, **msg):
        return steward.receive(self.dir, json.dumps(dict(uid="00ab", **msg)), self.by)

    def test_nothing_sent_is_not_judged(self):
        c = steward.check(self.dir, self.s)
        self.assertFalse(c["judged"])

    def test_every_candidate_and_game_contact_needs_a_call(self):
        self.send(candidates=["contact-1-2-100", "near_miss-3-4-200"], checked_until=400)
        out = self.send(calls={"contact-1-2-100": {"t0": 100.0, "t1": 101.0, "car_ids": [1, 2], "call": "ri"}}, done=True)
        self.assertTrue(any("near_miss-3-4-200" in m for m in out["missing"]))
        out = self.send(calls={"near_miss-3-4-200": {"t0": 200.0, "t1": 200.5, "car_ids": [3, 4], "call": "none"}})
        self.assertEqual(out["missing"], [])     # the contact at 3 s (start) is not asked for

    def test_a_game_contact_outside_every_call_blocks(self):
        self.send(candidates=[], checked_until=400, done=True)
        self.assertTrue(any("game contact at 100.0" in m for m in steward.check(self.dir, self.s)["missing"]))

    def test_scan_must_reach_the_end(self):
        self.send(candidates=[], checked_until=200, done=True,
                  calls={"c": {"t0": 100.0, "car_ids": [1, 2], "call": "none"}})
        self.assertTrue(any("scanned until" in m for m in steward.check(self.dir, self.s)["missing"]))

    def test_unknown_race_is_refused(self):
        out = steward.receive(self.dir, json.dumps({"uid": "ffff"}), self.by)
        self.assertFalse(out["ok"])

    def test_message_round_trip(self):
        import base64, zlib
        d = base64.urlsafe_b64encode(zlib.compress(b'{"uid":"00ab"}')).decode().rstrip("=")
        self.assertEqual(json.loads(steward.unpack(d))["uid"], "00ab")

    def test_replay_gets_the_calls(self):
        m = {"incidents": [{"t0": 100.0, "t1": 101.0, "drivers": [{"car": 1}, {"car": 2}]},
                           {"t0": 300.0, "t1": 301.0, "drivers": [{"car": 5}, {"car": 6}]}]}
        steward.hold(m)
        self.assertEqual(m["incidents"][0]["drivers"][0]["verdict"], "Being judged")
        steward.bundle_verdicts(m, {"x": {"t0": 100.2, "t1": 101.0, "car_ids": [1, 2], "call": "fault",
                                          "at_fault": [{"car": 2, "sev": 5}], "why": "w"}})
        self.assertEqual(m["incidents"][0]["verdict"]["at_fault"], 2)
        self.assertEqual([d["verdict"] for d in m["incidents"][0]["drivers"]], ["Not at fault", "At fault"])
        self.assertEqual(m["incidents"][1]["verdict"]["verdict"], "No further action")


if __name__ == "__main__":
    unittest.main()


def test_progress_counts_only_and_tops_out_below_100_until_judged(tmp_path):
    s = FakeSession(COLL, newest=400.0)
    s.meta["finished_at"] = __import__("time").time()
    by = lambda u: s if u == "00ab" else None
    steward.receive(str(tmp_path), json.dumps({"uid": "00ab", "candidates": ["a", "b", "c", "d"],
                                               "calls": {"a": {"t0": 1}, "b": {"t0": 2}}, "checked_until": 400}), by)
    got = steward.progress_public(str(tmp_path), {"x": s})["races"][0]
    assert (got["found"], got["judged_count"], got["judged"]) == (4, 2, False)
    assert got["pct"] == 60          # 20% scan (done) + 80% x 2/4 judged
    assert "calls" not in got        # unjudged calls stay private
    steward.receive(str(tmp_path), json.dumps({"uid": "00ab", "calls": {"c": {"t0": 3}, "d": {"t0": 4}}}), by)
    assert steward.progress_public(str(tmp_path), {"x": s})["races"][0]["pct"] == 99
    d = steward.load(str(tmp_path), "00ab")
    assert set(d["call_at"]) == {"a", "b", "c", "d"} and set(d["found_at"]) == {"a", "b", "c", "d"}


def test_judged_public_shows_only_judged(tmp_path):
    from live import steward
    steward.save(str(tmp_path), "aaaa", {"uid": "aaaa", "calls": {"x": {}}, "judged": True, "updates": 3})
    steward.save(str(tmp_path), "bbbb", {"uid": "bbbb", "calls": {}, "done": True})
    out = steward.judged_public(str(tmp_path))
    assert list(out) == ["aaaa"] and "updates" not in out["aaaa"]
    assert steward.judged_public(str(tmp_path), "bbbb") == {}


def test_reused_game_uid_becomes_its_own_session(tmp_path, monkeypatch):
    import struct, sys, types
    if "websockets" not in sys.modules:     # the server module needs websockets only for serving
        try:
            import websockets  # noqa: F401
        except ImportError:
            for name in ("websockets", "websockets.asyncio", "websockets.asyncio.server", "websockets.datastructures",
                         "websockets.exceptions", "websockets.http11"):
                m = sys.modules.setdefault(name, types.ModuleType(name))
                for attr in ("serve", "Headers", "ConnectionClosed", "Response"):
                    setattr(m, attr, object)
    from live import server
    monkeypatch.setattr(server, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(server, "sessions", {})
    monkeypatch.setattr(server, "current", {})
    raw = 0xfa1ce4831821d944

    def sess(track, stype=15):
        body = bytearray(8)
        body[6] = stype
        struct.pack_into("<b", body, 7, track)
        return bytes(body)

    head = (2025, 25, 1, 0, 1, 1, raw)
    a = server.route(raw, 0, head, sess(0))
    a.add(0, head + (0.0, 0, 0, 0, 255), sess(0))
    assert a.uid == raw
    b = server.route(raw, 0, head, sess(0))
    assert b is a                       # same track and session: same race
    c = server.route(raw, 0, head, sess(5))
    assert c.uid == 0x642b9d3a676ba551  # Monaco after Melbourne: what race-stats derive_uid gives too
