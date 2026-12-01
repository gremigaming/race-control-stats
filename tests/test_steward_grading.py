import json
import pathlib
import unittest

from bot import steward_grading as S

BATCH = {"stream": "1129a", "steward": True, "approved": True, "made": "2026-12-01", "title": "Stream 29 Nov · 5 steward calls I'm least sure about",
         "incidents": [{"id": f"1129-AUT-0{n}", "sid": "8f4b", "pick": "unsure", "track": "Austria", "lap": 1,
                        "drivers": [{"car": 1, "name": "#8 Stepino81"}, {"car": 2, "name": "#4 EthanMoonski"}]} for n in range(1, 6)]}


class StewardGradingTest(unittest.TestCase):
    def test_post_once_then_results_after_24h(self):
        now = 1_800_000_000
        self.assertEqual([a for a, _ in S.todo({}, [BATCH], now, "2026-12-01")], ["post"])
        self.assertEqual(S.todo({}, [BATCH], now, "2026-12-09"), [])   # old batches are never posted
        self.assertEqual(S.todo({}, [dict(BATCH, approved=False)], now, "2026-12-01"), [])   # never before GreMi saw it
        state = {"1129a": {"at": now}}
        self.assertEqual(S.todo(state, [BATCH], now + 3600, "2026-12-01"), [])
        self.assertEqual([a for a, _ in S.todo(state, [BATCH], now + S.WINDOW, "2026-12-02")], ["results"])
        state["1129a"]["results"] = now + S.WINDOW
        self.assertEqual(S.todo(state, [BATCH], now + 2 * S.WINDOW, "2026-12-02"), [])

    def test_announcement_links_the_incident_viewer(self):
        text = S.announcement(BATCH, 1_800_000_000)
        self.assertLess(len(text), 2000)
        self.assertIn("all/incidents?id=1129-AUT-01&sid=8f4b", text)
        self.assertNotIn("/race/", text)
        self.assertIn("Stepino81 vs EthanMoonski", text)

    def test_results_hold_every_answer(self):
        grades = {"1129-AUT-01": {"7": {"name": "ModA", "note": "hm", "parts": [
            {"t0": 57.1, "t1": 58.1, "real": True, "drivers": [
                {"name": "#8 Stepino81", "call": "fault", "type": "Divebomb", "severity": 4, "note": "late"},
                {"name": "#4 EthanMoonski", "call": "clear"}]}]}}}
        msgs = S.results(BATCH, grades)
        self.assertTrue(all(len(m) <= 2000 for m in msgs))
        self.assertIn("#8 Stepino81 at fault (Divebomb) sev 4 \"late\"", "\n".join(msgs))
        self.assertIn("1129-AUT-05", "\n".join(msgs))

    def test_real_batch_file_if_present(self):
        p = pathlib.Path(__file__).resolve().parents[2] / "race-stats" / "grading" / "stream-2026-11-29-a.json"
        if not p.exists():
            self.skipTest("no race-stats checkout")
        b = json.loads(p.read_text())
        self.assertEqual(len(S.picks(b)), 5)
        self.assertLess(len(S.announcement(b, 1_800_000_000)), 2000)


if __name__ == "__main__":
    unittest.main()
