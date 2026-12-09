import datetime
import json
import pathlib
import tempfile
import unittest

from bot import kick_warnings as K

DAY = "2026-12-04"
NOW = datetime.datetime.fromisoformat(DAY + "T21:00:00+01:00").timestamp()
FILES = ["Race_Silverstone_2026_12_04_20_17_45.json", "Race_Jeddah_2026_12_04_20_37_52.json",
         "Race_2_Brazil_2026_12_04_21_32_17.json"]


def item(base, streak=1.0, habit=1.0, quali=False):
    return {"base": base, "streak": streak, "habit": habit, "pos": 1.2, "quali": quali}


def session(file, *items, kick=None):
    se = {"file": file, "race": True, "stream": 0, "calc": list(items)}
    if kick is not None:
        se["kick"] = kick
    return se


def league(drivers):
    return {"streams": [{"date": DAY, "files": FILES}], "settings": {"kick_race": 25, "kick_stream": 40},
            "drivers": [{"name": n, "sessions": s} for n, s in drivers.items()]}


class KickWarningTests(unittest.TestCase):
    def test_kick_points_use_streak_and_habit_not_sr_tier(self):
        self.assertEqual(K.kick_points(session("x", item(5, streak=1.5), item(1, habit=1.5))), (9.0, 9.0))

    def test_kick_points_race_line_leaves_out_quali_but_stream_counts_it(self):
        self.assertEqual(K.kick_points(session("x", item(4), item(2, quali=True))), (4.0, 6.0))
        self.assertEqual(K.kick_points(session("x", item(4), item(2, quali=True), kick=3.5)), (3.5, 6.0))

    def test_track(self):
        self.assertEqual(K.track(FILES[2]), "Brazil")
        self.assertEqual(K.track("Race_Abu_Dhabi_2026_12_04_21_13_57.json"), "Abu Dhabi")

    def test_messages(self):
        done = {"warned": [], "over": []}
        both = K.message("Fuller", "Silverstone", 19, 37.5, (25, 40), done)
        self.assertTrue(both.startswith("🟡 WARNING | Fuller lost 19 penalty points at Silverstone and is on −37.5 this stream."))
        self.assertIsNone(K.message("Fuller", "Imola", 3, 38, (25, 40), done))  # stream warning only once
        over = K.message("Fuller", "Jeddah", 17, 54.5, (25, 40), done)
        self.assertIn("over the kick line of 40 per stream. Time to leave the lobby", over)
        self.assertIsNone(K.message("Fuller", "Spa", 16, 60, (25, 40), done))   # staff are on it
        self.assertIn("over the kick line of 25 in one race", K.message("NEX", "Brazil", 28.5, 28.5, (25, 40), done))
        self.assertIsNone(K.message("Reeky", "Brazil", 14.9, 14.9, (25, 40), done))

    def test_new_lines_once_per_race_and_skip_old_races_on_first_look(self):
        data = league({
            "Fuller": [session(FILES[0], item(16, streak=1.5)), session(FILES[1], item(14, streak=1.5))],
            "TTV/GreMi_Gaming": [session(FILES[1], item(30))],
            "NEX": [session(FILES[2], item(21, habit=1.5))],
        })
        state = {}
        out = K.new_lines(data, state, NOW)   # first look: only the newest race
        self.assertEqual(len(out), 1)
        self.assertIn("NEX lost 31.5", out[0])
        self.assertEqual(K.new_lines(data, state, NOW), [])
        state = {"stream": DAY, "seen": [], "warned": [], "over": []}
        out = K.new_lines(data, state, NOW)
        self.assertEqual([o.split(" lost")[0] for o in out], ["🟡 WARNING | Fuller", "🔴 KICK | Fuller", "🔴 KICK | NEX"])

    def test_ban_and_low_sr_once_after_the_newest_race(self):
        data = league({"Fuller": [session(FILES[0], item(2)), session(FILES[1], item(2))],
                       "Bad": [session(FILES[1], item(1))]})
        data["drivers"][0].update({"sr": 18.5, "history": [{"stream": -1, "sr": 24}]})
        data["drivers"][1].update({"sr": 0, "banned": True})
        state = {"stream": DAY, "seen": [], "warned": [], "over": []}
        out = K.new_lines(data, state, NOW)
        self.assertEqual(out, ["📉 LOW SR | Fuller dropped to 18.5 SR. That's close to a ban at 0, so every clean lap counts now 🙏",
                               "⛔ BAN | Bad's safety rating has dropped to 0, so they're banned from the lobby. Please leave the lobby now 🚪"])
        data["drivers"][0]["history"] = [{"stream": -1, "sr": 19}]   # already under 20 before: nothing
        self.assertIsNone(K.sr_line("Fuller", data["drivers"][0], 0, {"low": []}))

    def test_no_lines_outside_the_stream_day(self):
        data = league({"NEX": [session(FILES[2], item(30))]})
        self.assertEqual(K.new_lines(data, {}, NOW + 3 * 86400), [])

    def test_tiktok_lines_keep_two_hours(self):
        state = {}
        K.add_tiktok(state, ["a"], NOW - 3 * 3600)
        K.add_tiktok(state, ["b"], NOW)
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "kw.json"
            path.write_text(json.dumps(state))
            self.assertEqual([t["text"] for t in K.tiktok_lines(NOW, path)], ["b"])


if __name__ == "__main__":
    unittest.main()
