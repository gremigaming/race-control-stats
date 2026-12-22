import copy
import json
import random
import re
import unittest

from giveaway import engine as e

CFG = e.load_config()


def state(t=1000.0):
    return e.fresh(CFG, t)


def fill_bar(s, t=2000.0):
    e.add_points(s, CFG, "tw:filler", "filler", s["bar"]["goal"] - s["bar"]["points"], "Sub, Tier 1", t)


class Levels(unittest.TestCase):
    def test_ladder(self):
        self.assertEqual(e.level_info(CFG, 1), {"level": 1, "goal": 5000, "euro": 10})
        self.assertEqual(e.level_info(CFG, 3), {"level": 3, "goal": 7000, "euro": 14})
        self.assertEqual(e.level_info(CFG, 11), {"level": 11, "goal": 15000, "euro": 30})
        self.assertEqual(e.level_info(CFG, 12)["level"], 11)
        self.assertEqual(e.level_info(CFG, 0)["level"], 1)

    def test_page_preview_ladder_is_the_config(self):
        page = (e.HERE / "site" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(json.loads(re.search(r"const DEMO_LEVELS=(\{.*?\});", page)[1]), CFG["levels"])

    def test_realign_moves_only_the_named_filling_bar(self):
        cfg = dict(CFG, realign_bar=3)
        s = state()
        s["bar"].update(n=3, level=2, goal=2500, euro=12)
        e.add_points(s, cfg, "tw:a", "A", 1395, "Sub, Tier 1", 1100)
        s["signups"]["tw:x"] = {"key": "tw:x", "status": "in", "tickets": 4}
        before = copy.deepcopy(s)
        e.tick(s, cfg, 1200)
        self.assertEqual((s["bar"]["goal"], s["bar"]["euro"], s["bar"]["status"]), (6000, 12, "filling"))
        self.assertEqual(s["bar"]["points"], 1395)
        for k in ("points", "signups", "history", "prev_pace", "out"):
            self.assertEqual(s[k], before[k])
        for change in ({"n": 4}, {"status": "signup", "full_at": 1100, "reminded": True}):
            s = copy.deepcopy(before)
            s["bar"].update(change)
            e.tick(s, cfg, 1200)
            self.assertEqual(s["bar"]["goal"], 2500)

    def test_pace_moves_one_level(self):
        self.assertEqual(e.next_level(CFG, 3, 400, 380), 4)
        self.assertEqual(e.next_level(CFG, 3, 300, 380), 2)
        self.assertEqual(e.next_level(CFG, 1, 300, 380), 1)
        self.assertEqual(e.next_level(CFG, 11, 900, 380), 11)
        self.assertEqual(e.next_level(CFG, 3, 400, None), 3)


class Points(unittest.TestCase):
    def test_rates(self):
        s = state()
        s["bar"] = e.new_bar(CFG, 1, 11, 0)  # room for all of it
        e.sub(s, CFG, "1", "a", "1000", 1, 1)
        e.sub(s, CFG, "2", "b", "2000", 1, 1)
        e.sub(s, CFG, "3", "c", "3000", 1, 1)
        e.sub(s, CFG, "4", "d", "1000", 5, 1, gift=True)
        e.bits(s, CFG, "5", "e", 120, 1)
        self.assertEqual([e.points_of(s, f"tw:{i}") for i in "12345"], [250, 500, 1250, 1250, 120])

    def test_follow_once(self):
        s = state()
        e.follow(s, CFG, "tw", "1", "a", 1)
        e.follow(s, CFG, "tw", "1", "a", 2)
        self.assertEqual(e.points_of(s, "tw:1"), 50)

    def test_chat_needs_five_different_messages_per_block(self):
        s = state()
        for i in range(4):
            e.chat(s, CFG, "yt", "x", "X", "hello", 100 + i)  # the same line counts once
        for i in range(3):
            e.chat(s, CFG, "yt", "x", "X", f"line {i}", 200 + i)
        self.assertEqual(e.points_of(s, "yt:x"), 0)
        e.chat(s, CFG, "yt", "x", "X", "line 3", 300)
        self.assertEqual(e.points_of(s, "yt:x"), 10)
        for i in range(10):
            e.chat(s, CFG, "yt", "x", "X", f"more {i}", 400 + i)
        self.assertEqual(e.points_of(s, "yt:x"), 10)  # once per block
        for i in range(5):
            e.chat(s, CFG, "yt", "x", "X", f"next {i}", 1800 + i)
        self.assertEqual(e.points_of(s, "yt:x"), 20)

    def test_commands_dont_count(self):
        s = state()
        for i in range(6):
            e.chat(s, CFG, "tw", "x", "X", f"!cmd{i}", 100 + i)
        self.assertEqual(e.points_of(s, "tw:x"), 0)

    def test_watch(self):
        s = state()
        e.watch(s, CFG, [("1", "a")], 60, 1)
        self.assertEqual(e.points_of(s, "tw:1"), 25)

    def test_tiktok_like_goals_doubling(self):
        s = state()
        e.likes(s, CFG, "a", "A", 600, 1)
        e.likes(s, CFG, "b", "B", 500, 2)   # 1100: 1k goal, a and b
        self.assertEqual((e.points_of(s, "tt:a"), e.points_of(s, "tt:b")), (50, 50))
        e.likes(s, CFG, "c", "C", 800, 3)   # 1900: no new goal (2k)
        self.assertEqual(e.points_of(s, "tt:c"), 0)
        e.likes(s, CFG, "c", "C", 200, 4)   # 2100: 2k goal, c only
        self.assertEqual((e.points_of(s, "tt:a"), e.points_of(s, "tt:c")), (50, 50))

    def test_tiktok_follow_goals(self):
        s = state()
        for i in range(10):
            e.follow(s, CFG, "tt", str(i), f"f{i}", i)
        self.assertEqual(e.points_of(s, "tt:0"), 50)
        self.assertEqual(e.points_of(s, "tt:9"), 50)

    def test_points_stop_when_full(self):
        s = state()
        fill_bar(s)
        self.assertEqual(s["bar"]["status"], "signup")
        self.assertEqual(e.bits(s, CFG, "9", "late", 100, 3000), 0)
        out = {k: [m["text"] for m in v] for k, v in s["out"].items()}
        self.assertIn("€10 giveaway is OPEN", out["twitch"][0])
        self.assertIn("@Giveaway Ping", e.fill(CFG, "open_discord", ping="@Giveaway Ping", level=1, euro=10))
        self.assertTrue(out["tiktok"] and out["youtube"] and out["discord"])


class Tickets(unittest.TestCase):
    def test_boost_example(self):
        s = state()
        e.add_points(s, CFG, "tw:1", "apex", 635, "Sub", 1)
        acc = e.link(s, "tok", "tw:1", "apex", 1)
        s["accounts"][acc]["discord"] = {"id": "9", "name": "Apex", "roles": [
            1558583804170600478, 1086959872731512942, 1080809887195467787]}
        self.assertEqual(e.boost_of(s, CFG, acc)[1], 25)
        self.assertEqual(e.tickets_of(s, CFG, acc), 8)  # 1 free + 6.35 x 1.25 = 7.9 -> 7

    def test_boost_cap(self):
        s = state()
        acc = e.link(s, "tok", "tw:1", "a", 1)
        s["accounts"][acc]["discord"] = {"roles": [b["role"] for b in CFG["boosts"]]}
        self.assertEqual(e.boost_of(s, CFG, acc)[1], 50)

    def test_linked_accounts_add_up(self):
        s = state()
        e.add_points(s, CFG, "tw:1", "a", 150, "Sub", 1)
        e.add_points(s, CFG, "tt:a", "a.tt", 60, "Chat", 1)
        e.link(s, "tok", "tw:1", "a", 1)
        e.link(s, "tok", "tt:a", "a.tt", 1)
        self.assertEqual(e.tickets_of(s, CFG, "tw:1"), 3)  # 1 free + 2.1


class Signup(unittest.TestCase):
    def setUp(self):
        self.s = state()
        e.live(self.s, CFG, True, 1000)

    def test_not_open_yet(self):
        e.add_points(self.s, CFG, "tw:1", "a", 300, "Sub", 1)
        self.assertEqual(e.chat(self.s, CFG, "tw", "1", "a", "!giveaway", 1100), "not_open")

    def test_twitch_follow_checked_by_the_bot(self):
        s = self.s
        e.add_points(s, CFG, "tw:1", "a", 300, "Sub", 1100)
        fill_bar(s, 2000)
        e.take(s, "twitch")
        self.assertEqual(e.chat(s, CFG, "tw", "1", "a", "!giveaway", 2100), "pending")
        job = e.take(s, "jobs")[0]
        self.assertEqual((job["job"], job["uid"]), ("tw_follow", "1"))
        e.check_result(s, CFG, job["key"], job["idkey"], 1500)
        self.assertEqual(s["signups"]["tw:1"]["status"], "in")
        self.assertEqual(e.take(s, "twitch")[0]["text"], "✅ a is in with 4 tickets")

    def test_twitch_follow_after_bar_filled_refused(self):
        s = self.s
        e.add_points(s, CFG, "tw:1", "a", 300, "Sub", 1100)
        fill_bar(s, 2000)
        e.chat(s, CFG, "tw", "1", "a", "!giveaway", 2100)
        job = e.take(s, "jobs")[0]
        e.check_result(s, CFG, job["key"], job["idkey"], 2050)
        self.assertEqual(s["signups"]["tw:1"]["reason"], "late_follow")
        self.assertIn("follow before", e.take(s, "twitch")[-1]["text"])

    def test_tiktok_follower_from_before(self):
        s = self.s
        e.add_points(s, CFG, "tt:a", "a", 200, "Like goal", 1100)
        e.follow(s, CFG, "tt", "b", "b", 1200)
        e.add_points(s, CFG, "tt:b", "b", 200, "Like goal", 1200)
        fill_bar(s, 2000)
        self.assertEqual(e.chat(s, CFG, "tt", "a", "a", "!giveaway", 2100, tt_role=1), "in")
        e.follow(s, CFG, "tt", "c", "c", 2200)
        e.add_points(s, CFG, "tt:c", "c", 0, "x", 2200)
        self.assertEqual(e.chat(s, CFG, "tt", "b", "b", "!giveaway", 2300, tt_role=1), "in")
        self.assertEqual(e.chat(s, CFG, "tt", "a", "a", "!giveaway", 2400, tt_role=1), "already")

    def test_tiktok_late_follow(self):
        s = self.s
        e.add_points(s, CFG, "tt:a", "a", 200, "Like goal", 1100)
        fill_bar(s, 2000)
        e.follow(s, CFG, "tt", "a", "a", 2050)
        self.assertEqual(e.chat(s, CFG, "tt", "a", "a", "!giveaway", 2100, tt_role=1), "late_follow")

    def test_youtube_rules(self):
        s = self.s
        e.add_points(s, CFG, "yt:a", "a", 200, "Chat", 1100)
        e.add_points(s, CFG, "yt:b", "b", 200, "Chat", 1100)
        e.add_points(s, CFG, "yt:c", "c", 200, "Chat", 1100)
        e.chat(s, CFG, "yt", "a", "a", "hi", 1500)
        e.chat(s, CFG, "yt", "b", "b", "hi", 1500)
        fill_bar(s, 2000)
        # c chats only after the bar filled
        self.assertEqual(e.chat(s, CFG, "yt", "c", "c", "!giveaway", 2100), "yt_not_chatted")
        e.chat(s, CFG, "yt", "a", "a", "!giveaway", 2100)
        e.chat(s, CFG, "yt", "b", "b", "!giveaway", 2100)
        jobs = {j["idkey"]: j for j in e.take(s, "jobs")}
        e.check_result(s, CFG, "yt:a", "yt:a", "yes")
        e.check_result(s, CFG, "yt:b", "yt:b", "private")  # no earlier stream
        self.assertEqual(s["signups"]["yt:a"]["status"], "in")
        self.assertEqual(s["signups"]["yt:b"]["reason"], "yt_not_sub")
        self.assertEqual(set(jobs), {"yt:a", "yt:b"})

    def test_youtube_private_with_earlier_stream(self):
        s = self.s
        e.chat(s, CFG, "yt", "b", "b", "hi", 1100)
        e.live(s, CFG, False, 1200)
        e.live(s, CFG, True, 1300)
        e.add_points(s, CFG, "yt:b", "b", 200, "Chat", 1400)
        e.chat(s, CFG, "yt", "b", "b", "hello again", 1500)
        fill_bar(s, 2000)
        e.chat(s, CFG, "yt", "b", "b", "!giveaway", 2100)
        e.check_result(s, CFG, "yt:b", "yt:b", "private")
        self.assertEqual(s["signups"]["yt:b"]["status"], "in")

    def test_no_tickets_without_free_ticket(self):
        s = self.s
        cfg = dict(CFG, base_tickets=0)
        e.add_points(s, cfg, "tw:1", "a", 50, "Chat", 1100)
        fill_bar(s, 2000)
        self.assertEqual(e.chat(s, cfg, "tw", "1", "a", "!giveaway", 2100), "no_tickets")

    def test_bots_and_gremi_get_no_points(self):
        s = self.s
        e.watch(s, CFG, [("7", "StreamElements"), ("8", "gremi_gaming"), ("9", "fan")], 60, 1100)
        self.assertEqual(e.points_of(s, "tw:7"), 0)
        self.assertEqual(e.points_of(s, "tw:8"), 0)
        self.assertEqual(e.points_of(s, "tw:9"), CFG["rates"]["watch_per_hour"])
        fill_bar(s, 2000)
        self.assertEqual(e.chat(s, CFG, "tw", "8", "GreMi_Gaming", "!giveaway", 2100), "no_points")

    def test_reopen_on_go_live(self):
        s = self.s
        cfg = dict(CFG, base_tickets=1)
        e.add_points(s, cfg, "tw:1", "a", 50, "Chat", 1100)
        fill_bar(s, 2000)
        self.assertEqual(s["bar"]["status"], "signup")
        e.live(s, cfg, False, 3000)
        for d in ("twitch", "youtube", "tiktok", "discord"):
            e.take(s, d)
        e.live(s, cfg, True, 5000)
        self.assertEqual(s["bar"]["closes_at"], 5000 + 15 * 60)
        self.assertIn("15 minutes", e.take(s, "twitch")[0]["text"])
        e.tick(s, cfg, 5000 + 14 * 60)
        self.assertFalse(s["bar"]["signup_closed"])
        e.tick(s, cfg, 5000 + 15 * 60 + 1)
        self.assertTrue(s["bar"]["signup_closed"])
        self.assertIn("closed", e.take(s, "twitch")[-1]["text"])
        self.assertEqual(e.chat(s, cfg, "tw", "2", "b", "!giveaway", 6000), "closed_wait")
        self.assertEqual(s["bar"]["status"], "signup")  # never an auto-draw
        self.assertTrue(e.draw_now(s, cfg, 6100))

    def test_base_ticket(self):
        s = self.s
        cfg = dict(CFG, base_tickets=1)
        e.add_points(s, CFG, "tw:1", "a", 50, "Chat", 1100)
        e.add_points(s, CFG, "tw:2", "b", 250, "Sub", 1100)
        self.assertEqual([e.tickets_of(s, cfg, k) for k in ("tw:1", "tw:2", "tw:9")], [1, 3, 1])
        rows = {r["name"]: r for r in e.ticket_list(s, cfg)["people"]}
        self.assertEqual((rows["a"]["extra"], rows["a"]["tickets"]), (0, 1))
        self.assertEqual((rows["b"]["extra"], rows["b"]["with_base"]), (2, 3))
        fill_bar(s, 2000)
        e.chat(s, cfg, "tw", "1", "a", "!giveaway", 2100)
        e.check_result(s, cfg, "tw:1", "tw:1", 1500)
        self.assertEqual(s["signups"]["tw:1"]["tickets"], 1)  # 50 points is still in with the free ticket

    def test_site_signup_any_linked_platform(self):
        s = self.s
        e.add_points(s, CFG, "tw:1", "a", 300, "Sub", 1100)
        e.link(s, "tok", "tw:1", "a", 1100)
        e.link(s, "tok", "tt:a", "a.tt", 1100)
        s["tt_role"]["tt:a"] = 1
        fill_bar(s, 2000)
        self.assertEqual(e.signup(s, CFG, "tw:1", 2100), "in")  # the TikTok follow is enough


class Draw(unittest.TestCase):
    def ready(self):
        s = state()
        e.live(s, CFG, True, 1000)
        for i, pts in enumerate([500, 300]):
            e.add_points(s, CFG, f"tt:{i}", f"p{i}", pts, "x", 1100)
            s["tt_role"][f"tt:{i}"] = 1
        fill_bar(s, 2000)
        for i in range(2):
            e.chat(s, CFG, "tt", str(i), f"p{i}", "!giveaway", 2100, tt_role=1)
        for k in list(s["out"]):
            e.take(s, k)
        return s

    def test_claim(self):
        s = self.ready()
        self.assertTrue(e.draw_now(s, CFG, 3000, random.Random(1)))
        self.assertFalse(e.draw_now(s, CFG, 3001))
        d = s["draw"]
        self.assertEqual(d["status"], "spinning")
        winner = d["winner"]
        e.chat(s, CFG, "tt", winner.split(":")[1], d["name"], "too early", 3002)
        self.assertEqual(s["draw"]["status"], "spinning")
        e.tick(s, CFG, 3000 + CFG["spin_seconds"])
        self.assertEqual(s["draw"]["status"], "claim")
        self.assertIn("won the €10 giveaway", e.take(s, "tiktok")[0]["text"])
        e.chat(s, CFG, "tt", winner.split(":")[1], d["name"], "HERE", 3010)
        self.assertIsNone(s["draw"])
        self.assertEqual(s["bar"]["n"], 2)
        self.assertEqual(s["history"][0]["winner"], d["name"])
        self.assertEqual(s["last_draw"]["status"], "claimed")

    def test_no_claim_respins_without_them(self):
        s = self.ready()
        e.draw_now(s, CFG, 3000, random.Random(1))
        first = s["draw"]["winner"]
        e.tick(s, CFG, 3000 + CFG["spin_seconds"])
        e.tick(s, CFG, 3000 + CFG["spin_seconds"] + CFG["claim_seconds"] + 1)
        self.assertEqual(s["draw"]["status"], "spinning")
        self.assertNotEqual(s["draw"]["winner"], first)
        self.assertEqual(s["draw"]["seq"], 2)

    def test_empty_wheel_finishes(self):
        s = state()
        fill_bar(s)
        e.draw_now(s, CFG, 3000)
        self.assertEqual(s["bar"]["n"], 2)
        self.assertEqual(s["last_draw"]["status"], "empty")

    def test_level_up_when_faster(self):
        s = state()
        s["prev_pace"] = 100.0
        e.live(s, CFG, True, 0)
        s["stream"]["tick"] = 0
        e.tick(s, CFG, 30)
        s["bar"]["live_secs"] = 3600 * 2   # 5000 in 2 h = 2500/h
        fill_bar(s)
        e.draw_now(s, CFG, 3000)
        self.assertEqual(s["bar"]["level"], 2)
        self.assertEqual(s["bar"]["goal"], 6000)

    def test_reminder_once(self):
        s = self.ready()
        e.tick(s, CFG, 2000 + CFG["reminder_after_minutes"] * 60)
        e.tick(s, CFG, 2000 + CFG["reminder_after_minutes"] * 60 + 5)
        msgs = e.take(s, "twitch")
        self.assertEqual(len(msgs), 1)
        self.assertIn("2 in so far", msgs[0]["text"])


class Logins(unittest.TestCase):
    def test_code(self):
        s = state()
        tok = e.new_session(s, 1)
        code = e.make_code(s, CFG, tok, "tt", 1)
        self.assertEqual(e.chat(s, CFG, "tt", "lilly", "apex.lilly", f"!login {code}", 2), "login_ok")
        self.assertEqual(e.me(s, CFG, tok)["ids"], [{"p": "tt", "name": "apex.lilly"}])
        self.assertEqual(e.chat(s, CFG, "tt", "x", "x", f"!login {code}", 3), "login_bad")

    def test_code_wrong_platform_or_expired(self):
        s = state()
        tok = e.new_session(s, 1)
        code = e.make_code(s, CFG, tok, "yt", 1)
        self.assertEqual(e.chat(s, CFG, "tt", "x", "x", f"!login {code}", 2), "login_bad")
        self.assertEqual(e.chat(s, CFG, "yt", "x", "x", f"!login {code}", 10 ** 6), "login_bad")

    def test_link_moves_identity(self):
        s = state()
        e.link(s, "t1", "tt:a", "a", 1)
        e.link(s, "t2", "tw:1", "b", 1)
        e.link(s, "t2", "tt:a", "a", 2)
        self.assertNotIn("tt:a", s["accounts"])
        self.assertEqual(s["accounts"]["tw:1"]["ids"], ["tw:1", "tt:a"])


if __name__ == "__main__":
    unittest.main()
