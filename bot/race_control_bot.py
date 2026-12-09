"""Race Control's always-online Discord bot.

Anyone can tag it to chat (members get chat and their own data only, with a
cooldown, and are sent to feedback-and-suggestions for changes). When the owner
or an allow-listed moderator tags it, it shows "typing..." and
answers within seconds through one small Claude API call (bot/brain.py).
Anything it can't answer wakes Claude Code (a routine). Staff change requests
are posted by the bot itself in the change-requests channel; when the owner
reacts ✅ there, it wakes Claude to carry the change out. Claude logs every change
in the repo, and new bot code on main is loaded by itself (follow_updates).

Needs DISCORD_BOT_TOKEN, ROUTINE_ID and ROUTINE_FIRE_TOKEN in the environment.
With ANTHROPIC_API_KEY set, quick answers come from the Claude API; without it,
every tag goes to Claude Code.
Install with: pip install -r bot/requirements.txt
Run with: python3 -m bot.race_control_bot
"""
import asyncio
import datetime
import logging
import os
import pathlib
import subprocess
import time

import aiohttp
import anthropic
import discord

from bot.brain import Brain, HandOff
from bot.members import GUILD_ID, Members
from bot.profiles import write_profiles
from bot import (award_roles, checkin, giveaway, giveaway_link, kick_warnings, leaves, league_promos, mod_alerts, prestream, steward_grading,
                 scheduled_posts, socials_live, twitch_chat, welcome, wordle, youtube_chat)

from bot.replies import (CHANGE_REQUESTS_ID, FIRE_HEADERS, FIRE_URL, Cooldown, approval_body,
                         change_request, is_approval, is_staff, load_staff, needs_restart,
                         plain, tag_body)

ROUTINE_ID = os.environ["ROUTINE_ID"]
ROUTINE_TOKEN = os.environ["ROUTINE_FIRE_TOKEN"]
OWNER_ID, MOD_IDS = load_staff()
API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
members = Members()
brain = Brain(API_KEY, members) if API_KEY else None

log = logging.getLogger("race_control")
intents = discord.Intents.default()
intents.message_content = True
intents.members = True
bot = discord.Client(intents=intents,
                     allowed_mentions=discord.AllowedMentions.none())
try:  # the safety rating commands; a problem there must not stop the bot
    from bot import sr_roles
    sr_roles.setup(bot, GUILD_ID)
except Exception as e:  # pragma: no cover
    sr_roles = None
    logging.getLogger("race_control").warning("safety rating commands off: %s", e)
welcomer = welcome.Welcomer(bot, GUILD_ID)
posts = scheduled_posts.Runner(bot, GUILD_ID)
reminder = prestream.Runner(bot, GUILD_ID, OWNER_ID)
promos = league_promos.Watcher(bot, lambda m: is_staff(m.id, OWNER_ID, MOD_IDS) or getattr(
    getattr(m, "guild_permissions", None), "manage_messages", False))
try:  # a problem with the Wordle board must not stop the bot
    wordle.setup()
except Exception as e:  # pragma: no cover
    logging.getLogger("race_control").warning("wordle board setup failed: %s", e)
wordle_api = wordle._stats(os.environ["DISCORD_BOT_TOKEN"], GUILD_ID)


def tags_me(message):
    if bot.user in message.mentions:
        return True
    return any(r in message.role_mentions for r in message.guild.me.roles if r.managed)


async def wake_claude(body):
    headers = dict(FIRE_HEADERS, Authorization=f"Bearer {ROUTINE_TOKEN}")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
        async with s.post(FIRE_URL.format(ROUTINE_ID), headers=headers, data=body) as r:
            if r.status >= 300:
                raise RuntimeError(f"routine fire failed: {r.status}")


@bot.event
async def on_ready():
    log.info("Race Control is online as %s", bot.user)
    if sr_roles:
        asyncio.create_task(sr_roles.setup_ready(bot, GUILD_ID))
    if not members.backfilled():
        asyncio.create_task(backfill())
    if not getattr(bot, "saving", False):
        bot.saving = True
        asyncio.create_task(save_members())
        asyncio.create_task(follow_updates())
        twitch_chat.REPORTER = report_twitch
        runner = giveaway.Runner(bot, GUILD_ID, OWNER_ID, LOGS_CHANNEL_ID)
        twitch_chat.FILL = giveaway.chat_fill
        twitch_chat.ON_SUB = giveaway.on_sub
        giveaway.ANNOUNCE = announce
        quiet = checkin.Runner(bot, GUILD_ID, OWNER_ID, members)
        if sr_roles:
            sr_roles.CLICKS.append(runner.on_click)
            sr_roles.CLICKS.append(quiet.on_click)
        asyncio.create_task(runner.run())
        asyncio.create_task(quiet.run())
        asyncio.create_task(award_roles.run(bot, GUILD_ID, OWNER_ID, report_twitch))
        asyncio.create_task(twitch_chat.run(os.environ["DISCORD_BOT_TOKEN"]))
        asyncio.create_task(youtube_chat.run(os.environ["DISCORD_BOT_TOKEN"]))
        asyncio.create_task(giveaway_link.run())
        asyncio.create_task(mod_alerts.run(bot))
        asyncio.create_task(kick_warnings.run())
        asyncio.create_task(steward_grading.run(bot))
        asyncio.create_task(socials_live.run(bot, GUILD_ID))
        asyncio.create_task(welcomer.run())
        asyncio.create_task(posts.run())
        asyncio.create_task(reminder.run())
        asyncio.create_task(promos.run())
        asyncio.create_task(wordle.run(wordle_api))


LOGS_CHANNEL_ID = 1091494080741122148  # staff-only logs


async def announce(text):
    """Giveaway news in Twitch (and YouTube) chat, once the Twitch login runs."""
    if twitch_chat.ANNOUNCE:
        await twitch_chat.ANNOUNCE(text)


async def report_twitch(text):
    channel = bot.get_channel(LOGS_CHANNEL_ID) or await bot.fetch_channel(LOGS_CHANNEL_ID)
    await channel.send(f"🟣 Twitch: {text}", allowed_mentions=discord.AllowedMentions.none())


REPO_DIR = pathlib.Path(__file__).resolve().parents[1]
COMPARE_URL = "https://api.github.com/repos/gremigaming/race-control-stats/compare/{}...main"
UPDATE_EVERY = 300  # seconds
TRIED_FILE = pathlib.Path(os.environ.get("RACE_CONTROL_UPDATE_MARK",
                                         "/var/lib/race-control/update-tried"))


async def follow_updates():
    """Approved code changes go live by themselves: when main has new bot code,
    the bot stops and systemd starts it again, pulling main first (ExecStartPre).
    Each new main commit is tried once, so a failing pull can't loop."""
    while True:
        await asyncio.sleep(UPDATE_EVERY)
        try:
            head = subprocess.run(["git", "-C", str(REPO_DIR), "rev-parse", "HEAD"],
                                  capture_output=True, text=True, check=True).stdout.strip()
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
                async with s.get(COMPARE_URL.format(head)) as r:
                    if r.status != 200:
                        continue
                    data = await r.json()
            if data.get("ahead_by", 0) == 0:
                continue
            files = [f["filename"] for f in data.get("files", [])]
            latest = data["commits"][-1]["sha"] if data.get("commits") else ""
            tried = TRIED_FILE.read_text().strip() if TRIED_FILE.exists() else ""
            if not needs_restart(files) or latest == tried:
                continue
            TRIED_FILE.parent.mkdir(parents=True, exist_ok=True)
            TRIED_FILE.write_text(latest)
            log.info("new bot code on main (%s), restarting to load it", latest[:7])
            members.maybe_save(force=True)
            os._exit(0)  # systemd (Restart=always) pulls main and starts again
        except Exception as e:  # never let the updater take the bot down
            log.warning("update check failed: %s", e)


async def save_members():
    """Writes the member counts to disk every minute, even in quiet hours, and the
    member profiles once a night at PROFILES_AT UTC."""
    last_profiles = ""
    while True:
        await asyncio.sleep(60)
        members.maybe_save(force=True)
        now = datetime.datetime.now(datetime.timezone.utc)
        # Right after a start, then every night
        nightly = now.strftime("%H:%M") >= PROFILES_AT and last_profiles != now.date()
        if brain and (last_profiles == "" or nightly):
            last_profiles = now.date()
            guild = bot.get_guild(GUILD_ID)
            if guild:
                await write_profiles(brain.claude, members, guild)


async def backfill(days=90):
    """Once, on the first start with member memory: counts and archives the last 90 days."""
    after = discord.utils.utcnow() - datetime.timedelta(days=days)
    # Stop where live counting started, so nothing is counted twice
    started = min([m["first_seen"] for m in members.data.values()] + [time.time()])
    before = datetime.datetime.fromtimestamp(started, datetime.timezone.utc)
    seen = 0
    for guild in [g for g in bot.guilds if g.id == GUILD_ID]:
        channels = list(guild.text_channels) + list(guild.threads)
        for ch in channels:
            if not ch.permissions_for(guild.me).read_message_history:
                continue
            try:
                async for m in ch.history(limit=None, after=after, before=before,
                                            oldest_first=True):
                    if m.author.bot:
                        continue
                    at = m.created_at.timestamp()
                    members.message(m.author.id, plain(ch.name), at)
                    members.archive(m.id, m.author.id, plain(ch.name), m.clean_content, at)
                    seen += 1
            except discord.DiscordException as e:
                log.warning("backfill skipped %s: %s", ch.id, e)
    members.mark_backfilled()
    members.maybe_save(force=True)
    log.info("backfill done: %s messages", seen)
    guild = bot.get_guild(GUILD_ID)
    if brain and guild:
        await write_profiles(brain.claude, members, guild)


# Tags and plans Claude is working on: message id -> set when Claude's reply lands
waiting = {}
# The "🔎 research" note per tagged message: deleted once the answer lands
# (GreMi 2026-12-09: the note stayed above every researched answer)
research_notes = {}
FEEDBACK_CHANNEL_ID = 1556941698490306621  # feedback-and-suggestions
FEEDBACK_NOTE = ("I can't change the server, only the mods can ask for that. "
                 f"Drop your idea in <#{FEEDBACK_CHANNEL_ID}> and the team will look at it!")
MEMBER_CANT = "That one's beyond what I can check right now. A mod can help you out!"
REQUEST_NOTE = ("\U0001F4CB Change request posted in <#{}>. "
                "Once GreMi approves it with \u2705, Claude carries it out and replies there.")
REQUEST_FAILED = "\U0001F4FB I couldn't post in the change-requests channel. Try again in a minute."
cooldown = Cooldown()
# Posted when a quick answer isn't enough; Claude Code's answer follows in a minute
RESEARCH_NOTE = "\U0001F50E Let me do some research, I'll be back shortly."
TYPING_FOR = 300
PROFILES_AT = "03:00"  # UTC, before the 04:00 nightly update  # seconds to keep showing "Race Control is typing..."


async def type_until_answered(channel, message_id):
    done = waiting.setdefault(message_id, asyncio.Event())
    try:
        async with channel.typing():
            await asyncio.wait_for(done.wait(), TYPING_FOR)
    except asyncio.TimeoutError:
        log.warning("no answer for %s after %ss", message_id, TYPING_FOR)
    finally:
        waiting.pop(message_id, None)
        research_notes.pop(message_id, None)  # no answer came: the note stays


async def hand_over(channel, message_id, body, failed_text, reply_to):
    try:
        await wake_claude(body)
    except Exception as e:
        log.warning("%s", e)
        await reply_to.reply(failed_text, mention_author=False)
        return
    await type_until_answered(channel, message_id)


@bot.event
async def on_message(message):
    if not message.guild:
        return
    if message.guild.id == GUILD_ID:
        wordle.on_message(message, wordle_api)
    if not message.author.bot and message.guild.id == GUILD_ID:
        at = message.created_at.timestamp()
        members.message(message.author.id, plain(message.channel.name), at)
        members.archive(message.id, message.author.id, plain(message.channel.name),
                        message.clean_content, at)
        await welcomer.on_message(message)
        await promos.on_message(message)
    ref = message.reference.message_id if message.reference else None
    if message.author == bot.user and ref in waiting:
        waiting[ref].set()  # Claude answered, stop typing
        note = research_notes.pop(ref, None)
        if note is not None and note.id != message.id:
            try:
                await note.delete()
            except discord.DiscordException as e:
                log.info("research note not deleted: %s", e)
        return
    if message.author.bot or not tags_me(message):
        return
    staff = is_staff(message.author.id, OWNER_ID, MOD_IDS)
    if not staff and not cooldown.allow(message.author.id, time.time()):
        await message.add_reaction("\u23F3")  # slow down
        return
    if brain:
        try:
            async with message.channel.typing():
                text = await brain.answer(message, staff)
            secs = round(time.time() - message.created_at.timestamp())
            await message.reply(f"{text}\n-# \u23F1\uFE0F {secs} s", mention_author=False)
            return
        except HandOff as e:
            log.info("handing off (%s): %s", "staff" if staff else "member", e)
            if not staff:  # members never reach Claude Code or change anything
                await message.reply(FEEDBACK_NOTE if e.change else MEMBER_CANT,
                                    mention_author=False)
                return
            if e.change:
                await post_change_request(message, str(e))
                return
            research_notes[message.id] = await message.reply(RESEARCH_NOTE, mention_author=False)
        except anthropic.APIError as e:
            log.warning("Claude API failed, handing to Claude Code: %s", e)
    if not staff:
        return
    await hand_over(message.channel, message.id,
                    tag_body(message.channel.id, message.id, message.author.id),
                    "\U0001F4FB Radio trouble, I couldn't reach Claude. Try again in a minute.",
                    message)


async def post_change_request(message, request):
    """Staff change requests go straight to the change-requests channel, where
    GreMi's ✅ wakes Claude to carry them out (on_raw_reaction_add)."""
    try:
        channel = (bot.get_channel(CHANGE_REQUESTS_ID)
                   or await bot.fetch_channel(CHANGE_REQUESTS_ID))
        await channel.send(change_request(message.author.id, message.channel.id,
                                          message.jump_url, request))
    except discord.DiscordException as e:
        log.warning("change request not posted: %s", e)
        await message.reply(REQUEST_FAILED, mention_author=False)
        return
    await message.reply(REQUEST_NOTE.format(CHANGE_REQUESTS_ID), mention_author=False)


@bot.event
async def on_member_join(member):
    await welcomer.on_join(member)


@bot.event
async def on_member_remove(member):
    await welcomer.on_leave(member)
    await leaves.on_leave(bot, GUILD_ID, member)


@bot.event
async def on_voice_state_update(member, before, after):
    if (member.bot or member.guild.id != GUILD_ID
            or (before.channel is None) == (after.channel is None)):
        return
    members.voice(member.id, joined=after.channel is not None)


@bot.event
async def on_raw_reaction_add(payload):
    await posts.on_reaction(payload, added=True)
    if not payload.guild_id or payload.user_id != OWNER_ID:
        return
    channel = bot.get_channel(payload.channel_id) or await bot.fetch_channel(payload.channel_id)
    plan = await channel.fetch_message(payload.message_id)
    if not is_approval(str(payload.emoji), payload.user_id, OWNER_ID,
                       plan.author.id, bot.user.id, plan.content):
        return
    await hand_over(channel, plan.id, approval_body(channel.id, plan.id, payload.user_id),
                    "\U0001F4FB Radio trouble, I couldn't reach Claude. "
                    "Remove the \u2705 and add it again.", plan)


@bot.event
async def on_raw_reaction_remove(payload):
    await posts.on_reaction(payload, added=False)


def main():
    logging.basicConfig(level=logging.INFO)
    bot.run(os.environ["DISCORD_BOT_TOKEN"], log_handler=None)


if __name__ == "__main__":
    main()
