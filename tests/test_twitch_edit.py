"""Tests for twitch_edit.plan_week (no network)."""
import unittest

import twitch_edit as te


def have(id, start, end, title, recurring=False, cancelled=False, category="F1 25"):
    return {"id": id, "start_time": start, "end_time": end, "title": title,
            "category": {"name": category}, "is_recurring": recurring,
            "canceled_until": "2026-12-23T00:00:00Z" if cancelled else None}


def want(start, title, duration=120, category="F1 25"):
    return {"start": start, "title": title, "duration": duration, "category": category}


def kinds(plan):
    return [(k, (s or {}).get("id")) for k, s, _, _ in plan]


class PlanWeek(unittest.TestCase):
    A = have("a", "2026-12-22T14:00:00Z", "2026-12-22T16:00:00Z", "Lobbies")

    def test_same_stream_is_kept(self):
        self.assertEqual(kinds(te.plan_week([self.A], [want("2026-12-22T14:00:00Z", "Lobbies")])),
                         [("keep", "a")])

    def test_one_off_moved_is_edited(self):
        plan = te.plan_week([self.A], [want("2026-12-22T18:00:00Z", "Lobbies")])
        self.assertEqual(kinds(plan), [("edit", "a")])
        self.assertEqual(plan[0][3], {"start_time": "2026-12-22T18:00:00Z"})

    def test_weekly_change_cancels_and_adds_one_off(self):
        weekly = dict(self.A, is_recurring=True)
        plan = te.plan_week([weekly], [want("2026-12-22T14:00:00Z", "Lobbies", duration=180)])
        self.assertEqual(kinds(plan), [("cancel", "a"), ("add", None)])

    def test_rest_of_week_goes(self):
        weekly = have("w", "2026-12-24T14:00:00Z", "2026-12-24T16:00:00Z", "W", recurring=True)
        gone = have("g", "2026-12-25T14:00:00Z", "2026-12-25T16:00:00Z", "One-off")
        done = have("c", "2026-12-26T14:00:00Z", "2026-12-26T16:00:00Z", "C", True, True)
        plan = te.plan_week([weekly, gone, done], [want("2026-12-27T14:00:00Z", "New")])
        self.assertEqual(sorted(kinds(plan), key=str),
                         sorted([("add", None), ("cancel", "w"), ("delete", "g")], key=str))

    def test_cancelled_back_on_is_uncancelled(self):
        c = dict(self.A, canceled_until="x")
        self.assertEqual(kinds(te.plan_week([c], [want("2026-12-22T14:00:00Z", "Lobbies")])),
                         [("uncancel", "a")])

    def test_category_left_out_is_kept(self):
        plan = te.plan_week([self.A], [want("2026-12-22T14:00:00Z", "Lobbies", category="")])
        self.assertEqual(kinds(plan), [("keep", "a")])


if __name__ == "__main__":
    unittest.main()
