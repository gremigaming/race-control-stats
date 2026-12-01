"""Staff grading of the AI steward's least-sure calls (GreMi, 1 Dec 2026).

After every stream Claude picks the 5 calls the AI steward is least sure about, in GreMi's per-touch
grading format (race-stats grading/steward/<date>.json, index.json). Once GreMi approved a page
("approved": true, he sees it before any Discord post) Race Control:
- posts it once in 🛡️┃MOD-CHAT with a link to the staff page (/steward), where every staff member gives
  their own call per touch (nobody sees another staff member's answers, staff/steward.py);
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
RAW = "https://raw.githubusercontent.com/gremigaming/race-stats/main/grading/steward/"
STATE = pathlib.Path(os.environ.get("RACE_CONTROL_STEWARD_GRADING", "/var/lib/race-control/steward_grading.json"))
ANSWERS_FILE = pathlib.Path(os.environ.get("STEWARD_ANSWERS_FILE", "/var/lib/race-control/steward_answers.json"))
WINDOW = 24 * 3600      # answers are reviewed this long after the post
FRESH_DAYS = 3          # never post a batch made longer ago than this (no flood of old streams)
EVERY = 300
log = logging.getLogger("race_control.steward_grading")


# ---------------------------------------------------------------- texts

def picks(batch):
    return batch.get("items") or []


def _who(i):
    return " vs ".join(d.split(" ", 1)[-1] if d.startswith("#") else d for d in i.get("drivers") or [])


def announcement(batch, now):
    ps = picks(batch)
    day = (batch.get("title") or "").split("·")[-1].replace("stream", "").strip() or batch["stream"]
    lines = [f"🧑‍⚖️ **Stewards wanted: {day} stream**",
             f"These are the {len(ps)} calls from the last stream that Race Control is least sure about. "
             "Watch each one in the incident viewer, then give your opinion on the staff page (log in with Discord): "
             "agree, disagree or not sure, and on disagree your own call per touch (who was at fault, the type, "
             "a severity and a short note per driver). Other staff can't see your answers. "
             f"Answers are reviewed <t:{int(now + WINDOW)}:R>.", ""]
    for n, i in enumerate(ps, 1):
        race = (i.get("race") or "").split(" ", 2)[-1]
        lines.append(f"{n}. **{i['id']}** · {race} · {_who(i)} · [incident viewer](<{i['link']}>)")
    lines += ["", f"👉 Give your opinion here: <{STAFF_URL}/steward?s={batch['stream']}>",
              "Incidents you drove in are hidden for you."]
    return "\n".join(lines)


def _touch(n, t):
    if not t or not (t.get("who") or t.get("type")):
        return None
    if not t.get("who"):
        return f"  touch {n}: {t.get('type')}"
    per = t.get("per") or {}
    return f"  touch {n}: " + "; ".join(
        f"{w} at fault" + (f" ({per[w]['type']})" if (per.get(w) or {}).get("type") else "")
        + (f" sev {per[w]['sev']}" if (per.get(w) or {}).get("sev") is not None else "")
        + (f" \"{per[w]['note']}\"" if (per.get(w) or {}).get("note") else "") for w in t["who"])


def results(batch, answers):
    """[messages] with every answer on the batch, for the review (plain text, Discord-sized)."""
    by = answers.get(batch["stream"], {})
    blocks = []
    for i in picks(batch):
        rows = []
        for row in by.values():
            a = (row.get("answers") or {}).get(i["id"])
            if not a:
                continue
            rows.append(f"- {row.get('name', '?')}: {a.get('agree') or '?'}" + (f" | {a['note']}" if a.get("note") else ""))
            rows += [x for n, t in enumerate(a.get("touches") or [], 1) for x in [_touch(n, t)] if x]
        blocks.append(f"{i['id']} · {i.get('race', '')} · {len([r for r in rows if r.startswith('- ')])} answer(s)\n" + "\n".join(rows))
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


def todo(state, index, now, today):
    """[(action, stream)]: 'post' for an approved, fresh page never posted, 'results' 24 h after its post."""
    out = []
    for b in index or []:
        st = b.get("stream")
        s = state.get(st)
        if s is None:
            try:
                age = time.mktime(time.strptime(today, "%Y-%m-%d")) - time.mktime(time.strptime(st[:10], "%Y-%m-%d"))
            except (TypeError, ValueError):
                continue
            if b.get("approved") and age <= FRESH_DAYS * 86400:   # GreMi, 1 Dec 2026: he sees the page before any Discord post
                out.append(("post", st))
        elif not s.get("results") and now - s.get("at", now) >= WINDOW:
            out.append(("results", st))
    return out


# ---------------------------------------------------------------- Discord

async def run(bot):
    """Runs next to the Discord bot; never raises."""
    import aiohttp
    import discord
    none = discord.AllowedMentions.none()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30)) as session:
        async def raw(name):
            async with session.get(f"{RAW}{name}?t={int(time.time())}") as r:
                return await r.json(content_type=None) if r.status == 200 else None
        while True:
            try:
                state = read_json(STATE, {})
                now = time.time()
                for action, stream in todo(state, await raw("index.json"), now, time.strftime("%Y-%m-%d")):
                    b = await raw(f"{stream}.json")
                    if not b:
                        continue
                    if action == "post":
                        ch = bot.get_channel(MOD_CHAT) or await bot.fetch_channel(MOD_CHAT)
                        msg = await ch.send(announcement(b, now)[:2000], allowed_mentions=none)
                        state[stream] = {"at": now, "msg": msg.id, "ids": [i["id"] for i in picks(b)]}
                        log.info("steward page %s posted in mod chat", stream)
                    else:
                        ch = bot.get_channel(REVIEW_CHANNEL) or await bot.fetch_channel(REVIEW_CHANNEL)
                        for text in results(b, read_json(ANSWERS_FILE, {})):
                            await ch.send(text[:2000], allowed_mentions=none)
                        state[stream]["results"] = now
                        log.info("steward page %s: answers posted for the review", stream)
                    save_state(state)
            except Exception as e:   # never stop the bot
                log.warning("steward grading: %s", e)
            await asyncio.sleep(EVERY)
