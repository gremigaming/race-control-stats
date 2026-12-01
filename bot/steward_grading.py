"""Staff grading of the AI steward's least-sure calls (GreMi, 1 Dec 2026).

After every stream the site build picks the 5 calls the AI steward is least sure about (race-stats
scripts/telemetry/steward_picks.py, a batch with "steward": true in league/grading.json). Race Control
then:
- posts them once in 🛡️┃MOD-CHAT with a link to the staff page, where every staff member gives their own
  call per touch (blind: nobody sees the steward's call or another grade);
- 24 hours later posts every answer (staff and GreMi) in 🕵️┃MOD-TRACKER (only GreMi and Race Control see
  it), where Claude's review reads them and asks GreMi before changing a call or a steward rule.

The text builders at the top have no Discord code, so they can be tested on their own.
"""
import asyncio
import json
import logging
import os
import pathlib
import time

MOD_CHAT = 1080048914507513856      # 🛡️┃MOD-CHAT, staff only
REVIEW_CHANNEL = 1557356701794050148  # 🕵️┃MOD-TRACKER, only GreMi + Race Control
STAFF_URL = os.environ.get("STAFF_URL", "https://104-154-182-45.sslip.io").rstrip("/")
SITE = "https://gremigaming.github.io/race-stats/"
STATE = pathlib.Path(os.environ.get("RACE_CONTROL_STEWARD_GRADING", "/var/lib/race-control/steward_grading.json"))
GRADES_FILE = pathlib.Path(os.environ.get("STAFF_GRADES_FILE", "/var/lib/race-control/grades.json"))
WINDOW = 24 * 3600      # answers are reviewed this long after the post
FRESH_DAYS = 3          # never post a batch made longer ago than this (no flood of old streams)
EVERY = 300
CALLS = {"fault": "at fault", "shared": "shared blame", "clear": "not at fault", "out": "not involved"}
log = logging.getLogger("race_control.steward_grading")


# ---------------------------------------------------------------- texts

def steward_batches(published):
    return [b for b in published or [] if b.get("steward") and b.get("stream")]


def picks(batch):
    return [i for i in batch.get("incidents") or [] if i.get("pick") == "unsure"]


def viewer(i):
    q = f"id={i['id']}" + (f"&sid={i['sid']}" if i.get("sid") else "")
    return f"{SITE}all/incidents?{q}"


def _who(i):
    return " vs ".join(d["name"].split(" ", 1)[-1] if d["name"].startswith("#") else d["name"] for d in i.get("drivers") or [])


def announcement(batch, now):
    ps = picks(batch)
    day = batch.get("title", "").split("·")[0].replace("Stream", "").strip() or batch["stream"]
    lines = [f"🧑‍⚖️ **Stewards wanted: {day} stream**",
             f"These are the {len(ps)} calls from the last stream that Race Control is least sure about. "
             "Watch each one in the incident viewer, then give your own call on the staff page (log in with Discord). "
             "Judge every touch on its own: who was at fault, the type, a severity and a short note per driver. "
             "Nobody sees your answer or the steward's call, so it stays your own view. "
             f"Answers are reviewed <t:{int(now + WINDOW)}:R>.", ""]
    for n, i in enumerate(ps, 1):
        lines.append(f"{n}. **{i['id']}** · {i.get('track', '')} lap {i.get('lap', '?')} · {_who(i)} · [incident viewer](<{viewer(i)}>)")
    lines += ["", f"👉 Give your calls here: <{STAFF_URL}/grading?id={ps[0]['id'] if ps else ''}>",
              "Incidents you drove in are hidden for you."]
    return "\n".join(lines)


def _part(p):
    drv = "; ".join(f"{d['name']} {CALLS.get(d.get('call'), d.get('call'))}"
                    + (f" ({d['type']})" if d.get("type") else "")
                    + (f" sev {d['severity']}" if d.get("severity") and d.get("call") in ("fault", "shared") else "")
                    + (f" \"{d['note']}\"" if d.get("note") else "")
                    for d in p.get("drivers") or [] if d.get("call") != "out")
    real = "" if p.get("real", True) else " [no incident]"
    return f"  {p.get('t0')}-{p.get('t1')}s{real}: {drv}" + (f" | {p['note']}" if p.get("note") else "")


def results(batch, grades):
    """[messages] with every answer on the batch's picks, for the review (plain text, Discord-sized)."""
    blocks = []
    for i in picks(batch):
        gs = grades.get(i["id"], {})
        rows = [f"{i['id']} · {i.get('track', '')} lap {i.get('lap', '?')} · {len(gs)} answer(s)"]
        for g in gs.values():
            rows.append(f"- {g.get('name', '?')}" + (f": {g['note']}" if g.get("note") else ""))
            for p in g.get("parts") or []:
                rows.append(_part(p))
            if not g.get("parts"):
                rows.append(f"  {'real' if g.get('real') else 'no incident'}; at fault: {', '.join(g.get('at_fault') or []) or 'nobody'}; sev {g.get('severity')}")
        blocks.append("\n".join(rows))
    head = f"🗳️ Steward review data · {batch['stream']} · {batch.get('title', '')}"
    out, cur = [], head
    for b in blocks:
        b = b[:1800]
        if len(cur) + len(b) + 10 > 1900:
            out.append(cur)
            cur = f"🗳️ (more) {batch['stream']}"
        cur += "\n```\n" + b + "\n```"
    out.append(cur)
    return out


def read_json(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def save_state(state):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(STATE)


def todo(state, batches, now, today):
    """[(action, batch)]: 'post' for a fresh batch never posted, 'results' 24 h after its post."""
    out = []
    for b in batches:
        s = state.get(b["stream"])
        if s is None:
            made = b.get("made") or today
            try:
                fresh = (time.mktime(time.strptime(today, "%Y-%m-%d")) - time.mktime(time.strptime(made, "%Y-%m-%d"))) <= FRESH_DAYS * 86400
            except ValueError:
                fresh = False
            if fresh and picks(b) and b.get("approved"):   # GreMi, 1 Dec 2026: he sees the page before any Discord post
                out.append(("post", b))
        elif not s.get("results") and now - s.get("at", now) >= WINDOW:
            out.append(("results", b))
    return out


# ---------------------------------------------------------------- Discord

async def run(bot):
    """Runs next to the Discord bot; never raises."""
    import aiohttp
    import discord
    none = discord.AllowedMentions.none()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        while True:
            try:
                async with session.get(f"{SITE}league/grading.json?t={int(time.time())}") as r:
                    published = await r.json(content_type=None) if r.status == 200 else []
                state = read_json(STATE, {})
                now = time.time()
                for action, b in todo(state, steward_batches(published), now, time.strftime("%Y-%m-%d")):
                    if action == "post":
                        ch = bot.get_channel(MOD_CHAT) or await bot.fetch_channel(MOD_CHAT)
                        msg = await ch.send(announcement(b, now)[:2000], allowed_mentions=none)
                        state[b["stream"]] = {"at": now, "msg": msg.id, "ids": [i["id"] for i in picks(b)]}
                        log.info("steward picks %s posted in mod chat", b["stream"])
                    else:
                        ch = bot.get_channel(REVIEW_CHANNEL) or await bot.fetch_channel(REVIEW_CHANNEL)
                        for text in results(b, read_json(GRADES_FILE, {})):
                            await ch.send(text[:2000], allowed_mentions=none)
                        state[b["stream"]]["results"] = now
                        log.info("steward picks %s: answers posted for the review", b["stream"])
                    save_state(state)
            except Exception as e:   # never stop the bot
                log.warning("steward grading: %s", e)
            await asyncio.sleep(EVERY)
