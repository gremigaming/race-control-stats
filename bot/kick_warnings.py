"""Close-to-kick warnings in stream chat (GreMi 2026-12-09).

After each race, once the league data has the new race, Race Control posts one
line in Twitch and YouTube chat (and TikTok, through GreMi's OBS lobby dock and
Streamer.bot) for every driver who:
- lost WARN_RACE (15) or more kick points in that race, or
- is on WARN_STREAM (30) or more penalty points this stream (once per stream);
- went past a kick line itself (settings kick_race / kick_stream, 25 / 40 since
  2026-12-09): a public 🔴 KICK line asking them to leave and cool down, welcome
  back next stream. The mods still get their MOD-ALERTS post;
- hit SR 0 (⛔ BAN, leave the lobby) or dropped under 20 SR this stream (📉 LOW SR),
  once per stream. Emoji texts GreMi approved 2026-12-09.

Kick points (GreMi 2026-12-09) = the race's penalties with the dirty-streak and
repeat-habit multipliers, without the SR-tier multiplier; bonuses don't cancel
them. A race session's own "kick" number in safety.json is the race line (it leaves
out qualifying items that joined the race); the stream total sums the whole calc
(base x streak x habit), qualifying included, like the stream kick line.

Only while GreMi is live, only for the newest stream, one line per driver per
race, never repeated (STATE on the server). Mockup GreMi approved:
https://claude.ai/artifact/U8JDdEbCAFiFFPsKB1yj3B

The checks at the top have no network code, so they can be tested on their own.
"""
import asyncio
import datetime
import json
import logging
import os
import pathlib
import re
import time

WARN_RACE = 15       # kick points in one race (GreMi 2026-12-09)
WARN_STREAM = 30     # kick points in one stream
KICK_RACE, KICK_STREAM = 25, 40   # only if safety.json has no settings
EVERY = 60           # seconds between checks while live
TIKTOK_KEEP = 2 * 3600   # seconds a line stays in /dock.json for the dock to send on TikTok

LIVE_LEAGUE = "https://replays.gremigaming.com/league/"
PAGES_LEAGUE = "https://gremigaming.github.io/race-stats/league/"
STATE = pathlib.Path(os.environ.get("RACE_CONTROL_KICK_WARNINGS", "/var/lib/race-control/kick_warnings.json"))
HOST = re.compile(r"gremi_?gaming", re.I)   # GreMi himself never gets a warning
log = logging.getLogger("race_control.kick_warnings")


# ---------------------------------------------------------------- checks

def num(x):
    """-19.0 -> "19", 37.5 -> "37.5" (always shown without a sign)."""
    x = round(abs(float(x)), 1)
    return f"{x:g}"


def track(file):
    """Race_2_Brazil_2026_12_04_21_32_17.json -> "Brazil"."""
    m = re.match(r"(?:.*?_)?Race_(?:\d+_)?(.+?)_\d{4}_\d{2}_\d{2}_", file or "")
    return m.group(1).replace("_", " ") if m else (file or "the last race")


def kick_points(session):
    """(race, stream part) kick points of one race session: penalties x dirty streak x
    repeat habit, no SR-tier multiplier. The race line leaves out qualifying items that
    joined the race (the build's "kick" number wins when it has one); the stream total
    counts them, like the stream kick line does."""
    race = full = 0.0
    for i in session.get("calc") or []:
        base = float(i.get("base") or 0)
        if base > 0:
            pts = base * float(i.get("streak") or 1) * float(i.get("habit") or 1)
            full += pts
            if not i.get("quali"):
                race += pts
    if isinstance(session.get("kick"), (int, float)):
        race = float(session["kick"])
    return round(race, 2), round(max(full, race), 2)


def current_stream(streams, now):
    """Index of the stream going on now (today in Amsterdam, or last night before 08:00), else -1."""
    if not streams:
        return -1
    local = amsterdam(now)
    today = local.date().isoformat()
    yesterday = (local.date() - datetime.timedelta(days=1)).isoformat()
    last = streams[-1].get("date")
    return len(streams) - 1 if last == today or (last == yesterday and local.hour < 8) else -1


def amsterdam(now):
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.fromtimestamp(now, ZoneInfo("Europe/Amsterdam"))
    except Exception:
        return datetime.datetime.utcfromtimestamp(now + 3600)


def stream_races(safety, si):
    """[(file, [(driver, race kick points, stream part)])] for the races of stream si, in race order."""
    streams = safety.get("streams") or []
    order = [f for f in (streams[si].get("files") or []) if "Qualifying" not in f] if 0 <= si < len(streams) else []
    per = {}
    for d in safety.get("drivers") or []:
        name = d.get("name") or ""
        if not name or HOST.search(name):
            continue
        for se in d.get("sessions") or []:
            if se.get("stream") == si and se.get("race"):
                per.setdefault(se.get("file"), []).append((name, *kick_points(se)))
    files = [f for f in order if f in per] + sorted(f for f in per if f not in order)
    return [(f, per[f]) for f in files]


LEAVE = "Please leave the lobby for now. You're welcome to join again next stream 👋"
LOW_SR = 20          # SR below this gets one heads-up (GreMi 2026-12-09)


def message(name, where, race, stream, lines, done):
    """The line for one driver after one race, or None. done = this stream's
    {"warned": [...], "over": [...]} (driver lower names), updated here.
    Wording GreMi 2026-12-09: "lost X SR", "kick threshold of N SR loss"."""
    key = name.lower()
    kr, ks = lines
    over_race = race >= kr
    over_stream = stream >= ks and key not in done["over"]
    if over_race or over_stream:
        if over_stream:
            done["over"].append(key)
            done["warned"].append(key)
            what = (f"the kick thresholds of {num(kr)} SR loss in one race and {num(ks)} SR loss in one stream" if over_race
                    else f"the kick threshold of {num(ks)} SR loss in one stream")
            return f"🔴 KICK | {name} lost {num(race)} SR at {where} and {num(stream)} SR this stream, thereby breaching {what}. {LEAVE}"
        return f"🔴 KICK | {name} lost {num(race)} SR at {where}, thereby breaching the kick threshold of {num(kr)} SR loss in one race. {LEAVE}"
    if key in done["over"]:
        return None   # already past the stream line: no more warnings
    warn_race = race >= WARN_RACE
    warn_stream = stream >= WARN_STREAM and key not in done["warned"]
    if warn_stream:
        done["warned"].append(key)
    if warn_race and warn_stream:
        return (f"🟡 WARNING | {name} lost {num(race)} SR at {where} and {num(stream)} SR this stream. "
                f"The kick thresholds are {num(kr)} SR loss in one race and {num(ks)} SR loss in one stream. Clean laps from here please 🙏")
    if warn_race:
        return f"🟡 WARNING | {name} lost {num(race)} SR at {where}. The kick threshold is {num(kr)} SR loss in one race, so keep it clean next race 🙏"
    if warn_stream:
        return (f"🟡 WARNING | {name} lost {num(stream)} SR this stream. The kick threshold is {num(ks)} SR loss in one stream, "
                f"so one more messy race could mean a kick.")
    return None


def sr_line(name, driver, si, done):
    """⛔ ban (SR 0) or 📉 low SR (dropped under LOW_SR this stream), once per stream, or None."""
    key = name.lower()
    sr = driver.get("sr")
    if not isinstance(sr, (int, float)):
        return None
    if driver.get("banned") or sr <= 0:
        if key in done.setdefault("banned", []):
            return None
        done["banned"].append(key)
        return f"⛔ BAN | {name}'s safety rating has dropped to 0, so they're banned from the lobby. Please leave the lobby now 🚪"
    before = [h.get("sr") for h in driver.get("history") or [] if isinstance(h.get("stream"), int) and h["stream"] < si]
    was = before[-1] if before and isinstance(before[-1], (int, float)) else 50
    if sr < LOW_SR <= was and key not in done.setdefault("low", []):
        done["low"].append(key)
        return f"📉 LOW SR | {name} dropped to {num(sr)} SR. That's close to a ban at 0, so every clean lap counts now 🙏"
    return None


def new_lines(safety, state, now):
    """Lines to post for races not handled yet; updates state. A stream seen for the
    first time (new stream, or the bot restarted without state) only gets lines for its
    newest race, so a restart never floods chat with old races. Ban / low SR come from the
    driver's SR now, so only after the driver's newest race of the stream."""
    si = current_stream(safety.get("streams") or [], now)
    if si < 0:
        return []
    races = stream_races(safety, si)
    if not races:
        return []
    date = (safety["streams"][si] or {}).get("date")
    if state.get("stream") != date:
        state.clear()
        state.update({"stream": date, "seen": [f for f, _ in races[:-1]], "warned": [], "over": []})
    settings = safety.get("settings") or {}
    lines = (float(settings.get("kick_race") or KICK_RACE), float(settings.get("kick_stream") or KICK_STREAM))
    by_name = {d.get("name"): d for d in safety.get("drivers") or []}
    last = {}
    for file, drivers in races:
        for name, _, _ in drivers:
            last[name] = file
    totals, out = {}, []
    for file, drivers in races:
        fresh = file not in state["seen"]
        for name, pts, part in drivers:
            totals[name] = totals.get(name, 0.0) + part
            if fresh:
                ban = sr_line(name, by_name.get(name) or {}, si, state) if last[name] == file else None
                text = ban if ban and ban.startswith("⛔") else message(name, track(file), pts, totals[name], lines, state)
                if text:
                    out.append(text)
                if ban and not ban.startswith("⛔"):
                    out.append(ban)
        if fresh:
            state["seen"].append(file)
    return out


def add_tiktok(state, texts, now):
    """Keeps the lines for the dock, which sends them on TikTok through Streamer.bot."""
    keep = [t for t in state.get("tiktok", []) if now - t.get("at", 0) <= TIKTOK_KEEP]
    for i, text in enumerate(texts):
        keep.append({"id": f"{int(now)}-{i}", "at": now, "text": text})
    state["tiktok"] = keep[-30:]


def tiktok_lines(now, path=None):
    """What /dock.json hands the dock to post on TikTok (last TIKTOK_KEEP seconds)."""
    try:
        data = json.loads((path or STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [t for t in data.get("tiktok", []) if now - t.get("at", 0) <= TIKTOK_KEEP]


# ---------------------------------------------------------------- running

def read_state():
    try:
        data = json.loads(STATE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state):
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        tmp.replace(STATE)
    except OSError as e:
        log.warning("kick warnings state: %s", e)


async def fetch_safety(session):
    """league/safety.json like the site reads it: the live server (R2) first, Pages as fallback."""
    try:
        async with session.get(LIVE_LEAGUE + f"index.json?t={int(time.time())}") as r:
            if r.status == 200:
                path = ((await r.json(content_type=None)).get("assetPaths") or {}).get("safety.json")
                if path:
                    url = path if path.startswith("http") else LIVE_LEAGUE + path.lstrip("/")
                    async with session.get(url) as r2:
                        if r2.status == 200:
                            return await r2.json(content_type=None)
    except Exception as e:
        log.info("kick warnings: live league data: %s", e)
    async with session.get(PAGES_LEAGUE + f"safety.json?t={int(time.time())}") as r:
        return await r.json(content_type=None) if r.status == 200 else None


async def run():
    """Runs next to the Discord bot; never raises. Posts through twitch_chat.ANNOUNCE
    (Twitch + YouTube) while GreMi is live on Twitch."""
    import aiohttp
    from bot import twitch_chat
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        while True:
            try:
                room = twitch_chat.ROOM
                if room is not None and room.live and twitch_chat.ANNOUNCE:
                    safety = await fetch_safety(session)
                    if safety:
                        state = read_state()
                        now = time.time()
                        texts = new_lines(safety, state, now)
                        add_tiktok(state, texts, now)
                        save_state(state)
                        for text in texts:
                            await twitch_chat.ANNOUNCE(text)
                            log.info("kick warning: %s", text)
            except Exception as e:
                log.warning("kick warnings: %s", e)
            await asyncio.sleep(EVERY)
