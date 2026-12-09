import asyncio
import types
import unittest

from bot import live_status as ls

OFFLINE = "🔴┃𝗦𝗧𝗔𝗧𝗨𝗦: 𝗢𝗙𝗙𝗟𝗜𝗡𝗘"  # the real channel name on 2026-12-09


class FakeChannel:
    def __init__(self, name, category="『 📊 𝗦𝗧𝗔𝗧𝗦 』"):
        self.name = name
        self.category = types.SimpleNamespace(name=category)
        self.edits = []

    async def edit(self, name, reason=None):
        self.edits.append(name)
        self.name = name


class LiveStatusTest(unittest.TestCase):
    def test_names_match_stats_yml(self):
        self.assertEqual(ls.wanted_name(False), OFFLINE)
        self.assertEqual(ls.wanted_name(True), "🔴┃𝗦𝗧𝗔𝗧𝗨𝗦: 𝗟𝗜𝗩𝗘 𝗡𝗢𝗪")

    def test_find_channel_only_in_stats(self):
        other = FakeChannel(OFFLINE, "『 🎙️ 𝗩𝗢𝗜𝗖𝗘 𝗖𝗛𝗔𝗡𝗡𝗘𝗟𝗦 』")
        ch = FakeChannel(OFFLINE)
        guild = types.SimpleNamespace(voice_channels=[other, FakeChannel("🟣┃𝗧𝗪𝗜𝗧𝗖𝗛: 𝟭"), ch])
        self.assertIs(ls.find_channel(guild), ch)

    def test_switch_needs_two_readings_and_gap(self):
        sw = ls.Switch()
        self.assertIsNone(sw.decide(True, OFFLINE, 1000))         # first live reading
        name = sw.decide(True, OFFLINE, 1030)                     # confirmed
        self.assertEqual(name, ls.wanted_name(True))
        sw.renamed_at = 1030
        self.assertIsNone(sw.decide(True, name, 1060))            # already right
        sw.decide(False, name, 1090)
        self.assertIsNone(sw.decide(False, name, 1120))           # too soon after a rename
        self.assertEqual(sw.decide(False, name, 1340), OFFLINE)   # gap passed
        self.assertIsNone(sw.decide(None, name, 2000))            # unknown never renames

    def test_blip_does_not_rename(self):
        sw = ls.Switch()
        sw.decide(True, OFFLINE, 0)
        self.assertIsNone(sw.decide(False, OFFLINE, 30))
        self.assertIsNone(sw.decide(True, OFFLINE, 60))

    def test_update_renames_channel(self):
        ls.SWITCH = ls.Switch()
        ch = FakeChannel(OFFLINE)
        guild = types.SimpleNamespace(voice_channels=[ch])
        asyncio.run(ls.update(guild, True))
        asyncio.run(ls.update(guild, True))
        self.assertEqual(ch.edits, [ls.wanted_name(True)])


if __name__ == "__main__":
    unittest.main()
