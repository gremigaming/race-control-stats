import json
import pathlib
import unittest

from bot import steward_grading as S

PAGE = pathlib.Path(__file__).resolve().parents[2] / "race-stats" / "grading" / "steward" / "2026-11-29.json"
BATCH = {"stream": "2026-11-29", "title": "Staff grading · 29 Nov stream", "approved": True,
         "items": [{"id": f"1129-AUT-0{n}", "race": "29 Nov Austria", "drivers": ["#8 Stepino81", "#4 EthanMoonski"],
                    "link": f"https://gremigaming.github.io/race-stats/all/incidents?id=1129-AUT-0{n}&sid=8f4b"} for n in range(1, 6)]}


class StewardGradingTest(unittest.TestCase):
    def test_posts_only_approved_once_then_results_after_24h(self):
        now = 1_800_000_000
        idx = [{"stream": "2026-11-29", "approved": True}]
        self.assertEqual(S.todo({}, idx, now, "2026-12-01"), [("post", "2026-11-29")])
        self.assertEqual(S.todo({}, [{"stream": "2026-11-29", "approved": False}], now, "2026-12-01"), [])
        self.assertEqual(S.todo({}, idx, now, "2026-12-09"), [])   # old pages are never posted
        state = {"2026-11-29": {"at": now}}
        self.assertEqual(S.todo(state, idx, now + 3600, "2026-12-01"), [])
        self.assertEqual(S.todo(state, idx, now + S.WINDOW, "2026-12-02"), [("results", "2026-11-29")])
        state["2026-11-29"]["results"] = now + S.WINDOW
        self.assertEqual(S.todo(state, idx, now + 2 * S.WINDOW, "2026-12-02"), [])

    def test_announcement_links_the_incident_viewer_and_staff_page(self):
        text = S.announcement(BATCH, 1_800_000_000)
        self.assertLess(len(text), 2000)
        self.assertIn("all/incidents?id=1129-AUT-01&sid=8f4b", text)
        self.assertIn("/steward?s=2026-11-29", text)
        self.assertNotIn("/race/", text)
        self.assertIn("29 Nov stream", text)

    def test_results_hold_every_answer(self):
        ans = {"2026-11-29": {"7": {"name": "ModA", "answers": {"1129-AUT-01": {"agree": "no", "note": "hm", "touches": [
            {"who": ["#8 Stepino81"], "per": {"#8 Stepino81": {"type": "Rear-end", "sev": 4, "note": "late"}}}, {"who": [], "type": ""}]}}}}}
        text = "\n".join(S.results(BATCH, ans))
        self.assertIn("ModA: no | hm", text)
        self.assertIn('touch 1: #8 Stepino81 at fault (Rear-end) sev 4 "late"', text)
        self.assertIn("1129-AUT-05", text)

    def test_real_page_if_present(self):
        if not PAGE.exists():
            self.skipTest("no race-stats checkout")
        b = json.loads(PAGE.read_text())
        self.assertEqual(len(S.picks(b)), 5)
        self.assertLess(len(S.announcement(b, 1_800_000_000)), 2000)
        self.assertTrue(all("all/incidents?id=" in i["link"] for i in b["items"]))


if __name__ == "__main__":
    unittest.main()
