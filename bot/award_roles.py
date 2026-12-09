"""The five award roles and the VIP role (GreMi 2026-10-13).

Award roles: race-stats ranks the drivers over the last 5 finished streams
(league/awards.json, scripts/awards.py there). Each role goes to the best
driver who has linked their Discord (bot/links.py), never GreMi (then the next
one). GreMi 2026-11-12 (members: "it changes when there is no stream"): roles
move only when a new finished stream enters awards.json's "streams" list, never
on a timer or mid-stream, and a tie keeps the current holder. GreMi 2026-12-08:
each role moves at most once per stream (the stream's id must be newer than
the last one applied), only to a driver who raced in that stream, and a driver
gets one award at a time (the next best driver gets the others). Between streams a
holder is only replaced when they leave the server. Race Control says each
change in F1-CHAT (old ➜ new); that line is kept in the state file until it is
really posted, so a restart can't lose it. The roles
always have a holder while anyone linked qualifies.

VIP: members whose name matches one of the Twitch channel's VIPs get the VIP
role (GreMi's own Twitch login, channel:read:vips). It never removes VIP from
anyone; differences go to the staff LOGS channel once.

The choice at the top has no Discord code, so it can be tested on its own.
"""
import asyncio
import json
import logging
import os
import pathlib
import time

from bot import links as L
from bot.members import squash

AWARDS_URL = "https://gremigaming.github.io/race-stats/league/awards.json"
STATE = pathlib.Path(os.environ.get("RACE_CONTROL_AWARDS", "/var/lib/race-control/awards.json"))
F1_CHAT_ID = 1556941705322692608
VIP_ROLE = 1100007755332452472
EVERY = 1800  # seconds between checks
AWARDS = {  # key in awards.json -> role id
    "wins": 1472160002243428487,
    "fastest": 1472160757742571675,
    "dotd": 1472161256155775026,
    "overtakes": 1472162111588270151,
    "clean": 1472162335224238144,
}
log = logging.getLogger("race_control.awards")


def choose(state, ranking, linked, present, owner_id, new_stream, taken=()):
    """The holder of one award: (uid, row) or (None, None).
    state: {"uid", ...} or {}; ranking: best first; linked: {driver lower: uid};
    present: uids on the server; new_stream: a finished stream was added since the last pick;
    taken: uids that already got another award at this stream (one award each).
    GreMi 2026-12-08: a role only moves to a driver who raced in the newest stream
    (row "last"; rows without it, from an older awards.json, all count)."""
    holder = state.get("uid")
    if holder not in present or holder == owner_id:
        holder = None
    best = None
    for i, row in enumerate(ranking):
        uid = linked.get(row["name"].lower())
        if uid and uid != owner_id and uid in present and uid not in taken and row.get("last", True):
            best = (uid, row, i)
            break
    hrow = next(((r, i) for i, r in enumerate(ranking) if linked.get(r["name"].lower()) == holder),
                (None, None)) if holder else (None, None)
    if holder and (not new_stream or best is None):
        return holder, hrow[0]
    if holder and holder not in taken:
        row, i = hrow
        tied = row is not None and "value" in row and row["value"] == best[1].get("value")
        if best[0] == holder or tied or (i is not None and i < best[2]):
            return holder, row
    return (best[0], best[1]) if best else (None, None)


def newer(ids, state):
    """True when the newest finished stream is later than the last one applied."""
    return bool(ids) and "last_stream" in state and ids[-1] > state["last_stream"]


NOTIFY_ME = 1117766461147070554  # GreMi: only ping members who have Notify Me


def wants_pings(member):
    return member is not None and any(r.id == NOTIFY_ME for r in member.roles)


def vip_matches(vips, members):
    """{member id} whose name matches a Twitch VIP. vips: [(login, display)],
    members: [(id, [names])]."""
    keys = {squash(n) for pair in vips for n in pair if n}
    keys.discard("")
    return {uid for uid, names in members if any(n and squash(n) in keys for n in names)}


def read_state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE)


async def fetch_awards():
    import aiohttp
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
        async with s.get(AWARDS_URL) as r:
            return await r.json(content_type=None) if r.status == 200 else None


async def sync_awards(guild, owner_id, state):
    import discord
    data = await fetch_awards()
    if not data:
        await announce(guild, state, discord)  # still send what an earlier run missed
        return
    linked = {v["driver"].lower(): int(uid) for uid, v in L.Links().read().items()}
    present = {m.id for m in guild.members if not m.bot}
    now = time.time()
    # GreMi 2026-12-08: each role moves at most once per stream, after it ends. A stream
    # counts as new only when its id (date and time of its first race) is later than the
    # last one applied, so a stream list that wobbles back and forth moves nothing.
    ids = data.get("stream_ids") or []
    if ids and "last_stream" not in state:  # first run with this rule: keep today's holders
        state["last_stream"] = ids[-1]
        state.pop("applied", None)
        save_state(state)
    new_stream = newer(ids, state)
    taken = set()  # one award per driver at each stream
    try:
        for key, role_id in AWARDS.items():
            role = guild.get_role(role_id)
            if role is None:
                continue
            old = state.get(key, {})
            uid, row = choose(old, data["awards"].get(key, []), linked, present, owner_id, new_stream, taken)
            if uid is None:
                continue
            taken.add(uid)
            if uid != old.get("uid"):
                # The F1-CHAT line is saved together with the new holder, so a restart or a
                # failed send never loses it: announce() retries until it is posted.
                state[key] = {"uid": uid, "since": now}
                if row:
                    was = f"<@{old['uid']}> ➜ " if old.get("uid") else "➜ "
                    state.setdefault("pending", []).append(
                        {"text": f"🏆 **{role.name}**: {was}<@{uid}> ({row['text']})",
                         "uid": uid, "at": now})
                save_state(state)
            member = guild.get_member(uid)
            for m in list(role.members):
                if m.id != uid:
                    await m.remove_roles(role, reason="Award role moved to the best driver")
            if member and role not in member.roles:
                await member.add_roles(role, reason="Best over the last 5 streams")
        if new_stream:
            state["last_stream"] = ids[-1]
            save_state(state)
    finally:
        await announce(guild, state, discord)


PENDING_DAYS = 2  # an announcement that could not be sent for this long is dropped


async def announce(guild, state, discord):
    """Post the saved award changes in F1-CHAT, then forget them (only once sent)."""
    pending = [p for p in state.get("pending", []) if time.time() - p["at"] < PENDING_DAYS * 86400]
    if not pending:
        if state.pop("pending", None) is not None:
            save_state(state)
        return
    channel = guild.get_channel(F1_CHAT_ID) or await guild.fetch_channel(F1_CHAT_ID)
    winners = {p["uid"] for p in pending}
    await channel.send("\n".join(p["text"] for p in pending) + "\n-# Over the last 5 streams, "
                       "updated after each stream. Link your driver name in "
                       "<#1558730257593409628> to compete.",
                       allowed_mentions=discord.AllowedMentions(users=[
                           discord.Object(u) for u in winners if wants_pings(guild.get_member(u))]))
    state.pop("pending", None)
    save_state(state)
    log.info("award roles: announced %d change(s) in F1-CHAT", len(pending))


def login_problem(text):
    """True when Twitch refused the owner login itself (re-login needed)."""
    return "login refused" in text or ": 401" in text or ": 403" in text


async def sync_vips(guild, state, report):
    from bot import twitch_chat
    owner = twitch_chat.OWNER
    if owner is None or owner.me is None:
        return
    try:
        vips = await owner.vips()
    except Exception as e:
        text = str(e) or type(e).__name__
        if not login_problem(text):
            # a network hiccup or Twitch timeout, not the login: try again next round
            log.warning("award roles: Twitch VIPs not read this round (%s)", text)
            return
        if state.get("vip_error") != text:
            state["vip_error"] = text
            save_state(state)
            await report(f"can't read the Twitch VIPs ({text}); run the Twitch chat workflow with "
                         "'login-owner' again")
        return
    state.pop("vip_error", None)
    role = guild.get_role(VIP_ROLE)
    members = [(m.id, [m.nick, m.global_name, m.name]) for m in guild.members if not m.bot]
    matched = vip_matches(vips, members)
    for uid in matched:
        m = guild.get_member(uid)
        if role and m and role not in m.roles:
            await m.add_roles(role, reason="VIP on GreMi's Twitch")
    names = {squash(n) for uid in matched for n in dict(members)[uid] if n}
    unmatched = sorted(v[1] for v in vips if squash(v[0]) not in names and squash(v[1]) not in names)
    extra = sorted(m.display_name for m in (role.members if role else []) if m.id not in matched)
    note = (f"Twitch VIPs: {len(vips)}, matched on Discord: {len(matched)}. "
            f"Not found on Discord: {', '.join(unmatched) or 'none'}. "
            f"Discord VIP but not a Twitch VIP (kept): {', '.join(extra) or 'none'}.")
    if state.get("vip_note") != note:
        state["vip_note"] = note
        save_state(state)
        await report(note)


async def run(bot, guild_id, owner_id, report):
    await bot.wait_until_ready()
    await asyncio.sleep(60)
    state = read_state()
    while True:
        guild = bot.get_guild(guild_id)
        if guild:
            for job in (sync_awards(guild, owner_id, state), sync_vips(guild, state, report)):
                try:
                    await job
                except Exception as e:  # never let this take the bot down
                    log.warning("award/VIP roles: %s", e)
        await asyncio.sleep(EVERY)
