"""Giveaway v2: supporter points fill a community bar, then a weighted wheel draw
(GreMi, 7-8 Dec 2026; the full list of decisions is in the project's
giveaway-wheel/DECISIONS.md).

    filling   points come in from Twitch, YouTube and TikTok (by name, no login
              needed). Every entrant gets base_tickets free, plus 1 ticket per
              100 points this bar, times the Discord boost.
    signup    the bar is full: chats and Discord are told, people sign up with
              !giveaway or on the site until GreMi presses Draw now. Twitch and
              TikTok need a follow from before the bar filled; YouTube needs a
              chat this stream before the bar filled and a subscription (or, with
              private subscriptions, a chat in an earlier stream).
    drawing   the wheel spins (spin_seconds), then the winner has claim_seconds
              to type in chat on one of their linked platforms, else it spins
              again without them.
    done      the next bar starts at 0; its level goes up one if this bar filled
              faster (points per live hour) than the one before, down one if slower.

Everything here is plain data in, plain data out (no network), so it can be
tested on its own. giveaway/server.py keeps the state in one JSON file and
calls these functions; messages for the chats go into per-destination queues
that the bot (Twitch, YouTube), the OBS dock (TikTok) and the server itself
(Discord) take from.
"""
import contextlib
import copy
import hashlib
import json
import math
import os
import pathlib
import random
import secrets
import threading
import time

HERE = pathlib.Path(__file__).resolve().parent
CONFIG = HERE / "config.json"
PLATFORMS = ("tw", "yt", "tt")
CHATS = {"tw": "twitch", "yt": "youtube", "tt": "tiktok"}
FEED_SIZE = 30


def derived_key(secret, purpose):
    """The bot and dock keys, made from the Discord bot secret that both servers
    have, so no extra secret has to be copied between them."""
    import hmac
    return hmac.new(secret.encode(), f"giveaway-{purpose}".encode(), hashlib.sha256).hexdigest()[:32]


def load_config(path=CONFIG):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------- levels

def level_info(cfg, level):
    lv = cfg["levels"]
    level = max(1, min(int(level), lv["max_level"]))
    return {"level": level,
            "goal": lv["first_points"] + lv["step_points"] * (level - 1),
            "euro": lv["first_euro"] + lv["step_euro"] * (level - 1)}


def ladder(cfg):
    return [level_info(cfg, i) for i in range(1, cfg["levels"]["max_level"] + 1)]


def next_level(cfg, level, pace, prev_pace):
    """Faster than the bar before: up one. Slower: down one (never below 1)."""
    if pace is None or prev_pace is None or pace == prev_pace:
        return level_info(cfg, level)["level"]
    return level_info(cfg, level + (1 if pace > prev_pace else -1))["level"]


def new_bar(cfg, n, level, t):
    info = level_info(cfg, level)
    return dict(info, n=n, points=0.0, started=t, live_secs=0.0, status="filling",
                full_at=None, reminded=False)


def realign(s, cfg):
    """The bar named by config realign_bar takes its level's current goal and prize
    while it fills. Points, sign-ups and tickets stay. Never closes or fills a bar."""
    bar = s["bar"]
    info = level_info(cfg, bar["level"])
    if bar["n"] != cfg.get("realign_bar") or bar["status"] != "filling" or bar["points"] >= info["goal"]:
        return
    bar.update(goal=info["goal"], euro=info["euro"])


def fresh(cfg, t):
    return {"v": 1, "bar": new_bar(cfg, 1, 1, t), "prev_pace": None, "history": [],
            "points": {}, "feed": [], "accounts": {}, "index": {}, "sessions": {}, "codes": {},
            "signups": {}, "draw": None, "out": {}, "seq": 0,
            "stream": fresh_stream(0, False, t), "yt_streams": {}, "tw_followed": [],
            "tt_followed_at": {}, "tt_role": {}, "blocks": {}, "names": {}}


def fresh_stream(n, live, t):
    return {"n": n, "live": live, "started": t, "tt_likes": 0, "tt_like_goal": 0, "tt_like_who": [],
            "tt_follows": 0, "tt_follow_goal": 0, "tt_follow_who": [], "yt_first": {}, "tick": t}


# ---------------------------------------------------------------- outbox

def say(s, dest, text, **extra):
    """Queue a message (or a job, for dest "jobs") for one destination."""
    s["seq"] += 1
    s["out"].setdefault(dest, []).append(dict(extra, id=s["seq"], text=text))
    s["out"][dest] = s["out"][dest][-50:]


def say_chats(s, text_by_dest):
    for dest, text in text_by_dest.items():
        if text:
            say(s, dest, text)


def take(s, dest):
    items = s["out"].pop(dest, [])
    return items


def plural(n, word="ticket"):
    return f"{n} {word}" + ("" if n == 1 else "s")


def fill(cfg, key, **values):
    text = cfg["messages"][key]
    if "tickets" in values:
        values["tickets"] = plural(values["tickets"])
    for k, v in values.items():
        text = text.replace("{" + k + "}", str(v))
    return text


# ---------------------------------------------------------------- identities and points

def platform(idkey):
    return idkey.split(":", 1)[0]


def remember(s, idkey, name):
    if name:
        s["names"][idkey] = str(name)[:40]


def name_of(s, idkey):
    return s["names"].get(idkey) or idkey.split(":", 1)[-1]


def ids_of(s, key):
    """An account's identities, or the identity itself."""
    acc = s["accounts"].get(key)
    return list(acc["ids"]) if acc else [key]


def key_of(s, idkey):
    return s["index"].get(idkey, idkey)


def no_points(s, cfg, idkey):
    """GreMi and chat bots (config no_points): they never earn points or join."""
    names = {str(n).lower() for n in cfg.get("no_points", [])}
    return name_of(s, idkey).lower() in names


def add_points(s, cfg, idkey, name, pts, what, t):
    """Points for one identity this bar. Only while the bar fills; the point that
    fills it opens the sign-up. Returns the points that counted."""
    bar = s["bar"]
    remember(s, idkey, name)
    if pts <= 0 or bar["status"] != "filling" or no_points(s, cfg, idkey):
        return 0
    p = s["points"].setdefault(idkey, {"total": 0.0, "parts": {}})
    p["total"] += pts
    p["parts"][what] = p["parts"].get(what, 0) + pts
    bar["points"] += pts
    if pts >= 1:
        s["feed"].insert(0, {"t": t, "id": idkey, "name": name_of(s, idkey), "what": what,
                             "pts": round(pts, 1)})
        del s["feed"][FEED_SIZE:]
    if bar["points"] >= bar["goal"]:
        open_signup(s, cfg, t)
    return pts


def points_of(s, key):
    return sum(s["points"].get(i, {}).get("total", 0.0) for i in ids_of(s, key))


def boost_of(s, cfg, key):
    """Discord roles of the account: [(label, pct)], the total capped at boost_cap."""
    acc = s["accounts"].get(key) or {}
    roles = set(int(r) for r in ((acc.get("discord") or {}).get("roles") or []))
    seen, out = set(), []
    for b in cfg["boosts"]:
        if b["role"] in roles and b["label"] not in seen:
            seen.add(b["label"])
            out.append((b["label"], b["pct"]))
    return out, min(cfg["boost_cap"], sum(p for _, p in out))


def extra_tickets(s, cfg, key):
    """Tickets earned with points this bar: 1 per points_per_ticket, times the boost."""
    pts = points_of(s, key)
    _, pct = boost_of(s, cfg, key)
    return int(math.floor(pts / cfg["points_per_ticket"] * (1 + pct / 100) + 1e-9))


def tickets_of(s, cfg, key):
    """base_tickets (the free ticket every entrant gets) plus the extra tickets
    from points."""
    return int(cfg.get("base_tickets", 0)) + extra_tickets(s, cfg, key)


def ticket_list(s, cfg):
    """Staff view: everyone with points this bar or signed up, with their tickets
    now and with one free base ticket. Shown names only, no ids."""
    keys = {key_of(s, i) for i in s["points"]} | set(s["signups"])
    out = []
    for k in keys:
        _, pct = boost_of(s, cfg, k)
        extra = extra_tickets(s, cfg, k)
        su = s["signups"].get(k)
        out.append({"name": name_of(s, ids_of(s, k)[0]),
                    "platforms": sorted({platform(i) for i in ids_of(s, k)}),
                    "points": int(points_of(s, k)), "boost": pct, "extra": extra,
                    "parts": {w: round(v, 1) for i in ids_of(s, k)
                              for w, v in s["points"].get(i, {}).get("parts", {}).items()},
                    "tickets": tickets_of(s, cfg, k), "with_base": 1 + extra,
                    "signup": su["status"] if su else None})
    out.sort(key=lambda r: (-r["points"], r["name"].lower()))
    return {"bar": {k: s["bar"][k] for k in ("n", "level", "goal", "euro", "status")} | {"points": int(s["bar"]["points"])},
            "base_tickets": int(cfg.get("base_tickets", 0)), "per_ticket": cfg["points_per_ticket"], "people": out}


# ---------------------------------------------------------------- chat, watch, support

def chat(s, cfg, plat, uid, name, text, t, tt_role=None):
    """One chat message from Twitch, YouTube or TikTok. Handles !login, !giveaway,
    the winner's claim and chat points."""
    idkey = f"{plat}:{uid}"
    remember(s, idkey, name)
    st = s["stream"]
    if plat == "yt":
        st["yt_first"].setdefault(idkey, t)
        seen = s["yt_streams"].setdefault(idkey, [])
        if st["n"] not in seen:
            seen.append(st["n"])
            del seen[:-3]
    if plat == "tt" and tt_role is not None:
        s["tt_role"][idkey] = int(tt_role)
    claim(s, cfg, idkey, t)
    low = (text or "").strip().lower()
    words = low.split()
    if words[:1] == ["!login"] and len(words) > 1:
        return use_code(s, cfg, plat, idkey, words[1], t)
    if words[:1] == ["!giveaway"]:
        return signup_chat(s, cfg, plat, idkey, t)
    if low.startswith("!") or not low:
        return None
    chat_points(s, cfg, idkey, low, t)
    return None


def chat_points(s, cfg, idkey, low, t):
    r = cfg["rates"]
    block = int(t // (r["chat_block_minutes"] * 60))
    b = s["blocks"].get(idkey)
    if not b or b["b"] != block:
        b = s["blocks"][idkey] = {"b": block, "m": [], "done": False}
    h = hashlib.sha1(" ".join(low.split()).encode()).hexdigest()[:10]
    if b["done"] or h in b["m"]:
        return
    b["m"].append(h)
    if len(b["m"]) >= r["chat_block_messages"]:
        b["done"], b["m"] = True, []
        add_points(s, cfg, idkey, None, r["chat_block"], "Chat, 30 min", t)


def watch(s, cfg, viewers, minutes, t):
    """Twitch viewers seen in chat's viewer list: [(user id, name)] for `minutes`."""
    pts = cfg["rates"]["watch_per_hour"] * minutes / 60
    for uid, name in viewers:
        add_points(s, cfg, f"tw:{uid}", name, pts, "Watching", t)


def sub(s, cfg, uid, name, tier, count, t, gift=False):
    pts = cfg["rates"]["sub_tier"].get(str(tier), cfg["rates"]["sub_tier"]["1000"]) * max(1, count)
    what = (f"{count} gifted subs" if count > 1 else "Gifted sub") if gift else "Sub"
    tier_n = {"1000": 1, "2000": 2, "3000": 3}.get(str(tier))
    return add_points(s, cfg, f"tw:{uid}", name, pts, f"{what}, Tier {tier_n or 1}", t)


def bits(s, cfg, uid, name, amount, t):
    return add_points(s, cfg, f"tw:{uid}", name, cfg["rates"]["bit"] * amount, f"{amount} bits", t)


def follow(s, cfg, plat, uid, name, t):
    idkey = f"{plat}:{uid}"
    remember(s, idkey, name)
    if plat == "tw":
        if idkey in s["tw_followed"]:
            return 0
        s["tw_followed"].append(idkey)
        return add_points(s, cfg, idkey, name, cfg["rates"]["twitch_follow"], "Followed", t)
    if plat == "tt":
        s["tt_followed_at"][idkey] = t
        s["tt_role"][idkey] = max(1, s["tt_role"].get(idkey, 0))
        st = s["stream"]
        st["tt_follows"] += 1
        if idkey not in st["tt_follow_who"]:
            st["tt_follow_who"].append(idkey)
        goals = cfg["tiktok_follow_goals"]
        if st["tt_follow_goal"] < len(goals) and st["tt_follows"] >= goals[st["tt_follow_goal"]]:
            goal = goals[st["tt_follow_goal"]]
            st["tt_follow_goal"] += 1
            for who in st["tt_follow_who"]:
                add_points(s, cfg, who, None, cfg["rates"]["tiktok_goal"], f"Follow goal {goal}", t)
            st["tt_follow_who"] = []
    return 0


def like_goal(cfg, i):
    g = cfg["tiktok_like_goals"]
    return g["first"] * g["factor"] ** i


def likes(s, cfg, uid, name, count, t):
    """TikTok likes: every like goal (1k, 2k, 4k ...) this stream gives each person
    who liked since the goal before it tiktok_goal points."""
    idkey = f"tt:{uid}"
    remember(s, idkey, name)
    st = s["stream"]
    st["tt_likes"] += max(0, int(count))
    if idkey not in st["tt_like_who"]:
        st["tt_like_who"].append(idkey)
    crossed = False
    while st["tt_likes"] >= like_goal(cfg, st["tt_like_goal"]):
        goal = like_goal(cfg, st["tt_like_goal"])
        st["tt_like_goal"] += 1
        label = f"Like goal {goal // 1000}k" if goal % 1000 == 0 else f"Like goal {goal}"
        for who in st["tt_like_who"]:
            add_points(s, cfg, who, None, cfg["rates"]["tiktok_goal"], label, t)
        crossed = True
    if crossed:  # one batch can pass two goals: its likers get both
        st["tt_like_who"] = []


def live(s, cfg, is_live, t):
    """The stream started or ended (Twitch is the clock for live time)."""
    st = s["stream"]
    if is_live and not st["live"]:
        s["stream"] = fresh_stream(st["n"] + 1, True, t)
        reopen(s, cfg, t)
    elif not is_live and st["live"]:
        st["live"] = False


# ---------------------------------------------------------------- sign-up

def reopen(s, cfg, t):
    """GreMi 13 Dec: a bar still in sign-up when a new stream starts gets a
    reopen_minutes sign-up window, then sign-up closes and GreMi draws."""
    bar, mins = s["bar"], int(cfg.get("reopen_minutes", 0))
    if bar["status"] != "signup" or mins <= 0:
        return
    bar.update(closes_at=t + mins * 60, signup_closed=False, reminded=True)
    refresh_tickets(s, cfg)
    v = {"euro": bar["euro"], "level": bar["level"], "mins": mins}
    say_chats(s, {"twitch": fill(cfg, "reopen", **v), "youtube": fill(cfg, "reopen", **v),
                  "tiktok": fill(cfg, "reopen", **v), "discord": fill(cfg, "reopen_discord", **v)})


def refresh_tickets(s, cfg):
    """Signed-up people's tickets with the current rules (e.g. a new base ticket)."""
    for su in s["signups"].values():
        if su["status"] in ("in", "pending"):
            su["tickets"] = tickets_of(s, cfg, su["key"])


def signup_closed(s):
    return s["bar"]["status"] == "signup" and bool(s["bar"].get("signup_closed"))


def open_signup(s, cfg, t):
    bar = s["bar"]
    bar.update(status="signup", full_at=t, points=float(bar["goal"]))
    v = {"euro": bar["euro"], "level": bar["level"]}
    say_chats(s, {"twitch": fill(cfg, "open_twitch", **v), "youtube": fill(cfg, "open_youtube", **v),
                  "tiktok": fill(cfg, "open_tiktok", **v), "discord": fill(cfg, "open_discord", **v)})


def signup_chat(s, cfg, plat, idkey, t):
    """!giveaway in a chat. The answer goes to that chat."""
    dest = CHATS[plat]
    key = key_of(s, idkey)
    res = signup(s, cfg, key, t, via=idkey)
    name = name_of(s, idkey)
    su = s["signups"].get(key) or {}
    text = {"in": fill(cfg, "joined", name=name, tickets=su.get("tickets", 0)),
            "already": fill(cfg, "already", name=name, tickets=su.get("tickets", 0)),
            "not_open": fill(cfg, "not_open", name=name, points=int(s["bar"]["points"]),
                             goal=s["bar"]["goal"]),
            "closed": fill(cfg, "closed", name=name),
            "closed_wait": fill(cfg, "closed_wait", name=name),
            "no_tickets": fill(cfg, "no_tickets", name=name, per=cfg["points_per_ticket"]),
            "late_follow": fill(cfg, "late_follow", name=name),
            "yt_not_chatted": fill(cfg, "yt_not_chatted", name=name),
            "yt_not_sub": fill(cfg, "yt_not_sub", name=name)}.get(res)
    if text:
        say(s, dest, text)
    return res


def signup(s, cfg, key, t, via=None):
    """Sign up an account or a single identity. via: the identity that typed
    !giveaway (only that one is checked); None from the site (every linked
    identity is checked, one that passes is enough).
    Returns in, already, pending, not_open, closed, no_tickets or a refusal reason."""
    bar = s["bar"]
    if bar["status"] == "filling":
        return "not_open"
    if bar["status"] != "signup":
        return "closed"
    if signup_closed(s):
        return "closed_wait"
    su = s["signups"].get(key)
    if su and su["status"] == "in":
        return "already"
    if su and su["status"] == "pending":
        return "pending"
    if any(no_points(s, cfg, i) for i in ([via] if via else ids_of(s, key))):
        return "no_points"
    tickets = tickets_of(s, cfg, key)
    if tickets < 1:
        return "no_tickets"
    ids = [via] if via else ids_of(s, key)
    su = s["signups"][key] = {"key": key, "name": name_of(s, via or ids[0]), "tickets": tickets,
                              "status": "pending", "reason": None, "t": t, "via": via,
                              "checks": {i: None for i in ids}, "reply": CHATS[platform(via)] if via else None}
    for i in ids:
        ok, why = quick_check(s, i)
        if ok is None:  # the bot asks Twitch or YouTube
            say(s, "jobs", "", job="tw_follow" if platform(i) == "tw" else "yt_sub",
                key=key, idkey=i, uid=i.split(":", 1)[1], since=bar["full_at"])
        else:
            su["checks"][i] = (ok, why)
    return settle(s, cfg, key, quiet=True) or "pending"


def quick_check(s, idkey):
    """What can be decided here: (True/False, reason), or (None, None) when the
    bot has to ask the platform."""
    full_at = s["bar"]["full_at"]
    plat = platform(idkey)
    if plat == "tt":
        followed = s["tt_followed_at"].get(idkey)
        if s["tt_role"].get(idkey, 0) >= 1 and not (followed and followed >= full_at):
            return True, None
        return False, "late_follow"
    if plat == "yt":
        first = s["stream"]["yt_first"].get(idkey)
        if not first or first >= full_at:
            return False, "yt_not_chatted"
        return None, None
    return None, None


def check_result(s, cfg, key, idkey, answer):
    """The bot's answer: Twitch "followed_at" (unix time, 0 = not following),
    YouTube "yes", "no" or "private"."""
    su = s["signups"].get(key)
    if not su or su["status"] != "pending" or idkey not in su["checks"]:
        return None
    full_at = s["bar"]["full_at"]
    if platform(idkey) == "tw":
        ok = bool(answer) and float(answer) < full_at
        su["checks"][idkey] = (ok, None if ok else "late_follow")
    else:
        if answer == "yes":
            res = (True, None)
        elif answer == "private":
            earlier = any(n < s["stream"]["n"] for n in s["yt_streams"].get(idkey, []))
            res = (True, None) if earlier else (False, "yt_not_sub")
        else:
            res = (False, "yt_not_sub")
        su["checks"][idkey] = res
    return settle(s, cfg, key)


def settle(s, cfg, key, quiet=False):
    """Decide a pending sign-up once one check passed or all failed."""
    su = s["signups"][key]
    results = [c for c in su["checks"].values() if c is not None]
    if any(c[0] for c in results):
        su["status"], su["reason"] = "in", None
        su["tickets"] = tickets_of(s, cfg, key)
    elif len(results) == len(su["checks"]):
        su["status"], su["reason"] = "refused", results[0][1] if results else "late_follow"
    else:
        return None
    if su["reply"] and not quiet:
        name = su["name"]
        text = (fill(cfg, "joined", name=name, tickets=su["tickets"]) if su["status"] == "in"
                else fill(cfg, su["reason"], name=name))
        say(s, su["reply"], text)
    return su["status"] if su["status"] == "in" else su["reason"]


# ---------------------------------------------------------------- the draw

def entries(s):
    return [su for su in s["signups"].values() if su["status"] == "in" and su["tickets"] > 0]


def pick(s, rng=random):
    out = set((s["draw"] or {}).get("out") or [])
    pool = [e for e in entries(s) if e["key"] not in out]
    total = sum(e["tickets"] for e in pool)
    if not total:
        return None
    r = rng.random() * total
    for e in pool:
        r -= e["tickets"]
        if r < 0:
            return e
    return pool[-1]


def draw_now(s, cfg, t, rng=random):
    """GreMi pressed Draw now in the dock: sign-up closes, the wheel spins."""
    bar = s["bar"]
    if bar["status"] != "signup":
        return False
    bar["status"] = "drawing"
    refresh_tickets(s, cfg)
    for su in s["signups"].values():
        if su["status"] == "pending":
            su["status"], su["reason"] = "refused", "too_late"
    s["draw"] = {"seq": 0, "out": [], "status": None, "winner": None}
    spin(s, cfg, t, rng)
    return True


def spin(s, cfg, t, rng=random):
    d = s["draw"]
    e = pick(s, rng)
    d["seq"] += 1
    if e is None:
        d.update(status="empty", winner=None, name=None, at=t)
        say_chats(s, {c: fill(cfg, "no_entries", euro=s["bar"]["euro"]) for c in ("twitch", "youtube", "tiktok")})
        finish(s, cfg, t, winner=None)
        return None
    d.update(status="spinning", winner=e["key"], name=e["name"], tickets=e["tickets"], spin_at=t,
             claim_from=t + cfg["spin_seconds"], claim_until=t + cfg["spin_seconds"] + cfg["claim_seconds"])
    return e


def claim(s, cfg, idkey, t):
    d = s["draw"]
    if not d or d.get("status") not in ("spinning", "claim") or d.get("winner") is None:
        return False
    if idkey not in ids_of(s, d["winner"]) or not (d["claim_from"] <= t <= d["claim_until"]):
        return False
    d["status"], d["claimed_by"] = "claimed", idkey
    say_chats(s, {c: fill(cfg, "claimed", name=d["name"], euro=s["bar"]["euro"])
                  for c in ("twitch", "youtube", "tiktok")})
    say(s, "discord", f"🏆 {d['name']} won the €{s['bar']['euro']} giveaway (Level {s['bar']['level']}).")
    finish(s, cfg, t, winner=d["name"])
    return True


def tick(s, cfg, t):
    """Every few seconds: live time, the halfway reminder, the wheel and the claim clock."""
    realign(s, cfg)
    st, bar = s["stream"], s["bar"]
    dt = max(0.0, min(60.0, t - st.get("tick", t)))
    st["tick"] = t
    if st["live"] and bar["status"] == "filling":
        bar["live_secs"] += dt
    if (bar["status"] == "signup" and bar.get("closes_at") and not bar.get("signup_closed")
            and t >= bar["closes_at"]):
        bar["signup_closed"] = True
        for su in s["signups"].values():
            if su["status"] == "pending":
                su["status"], su["reason"] = "refused", "too_late"
        text = fill(cfg, "signup_closed", euro=bar["euro"], count=len(entries(s)))
        say_chats(s, {c: text for c in ("twitch", "youtube", "tiktok", "discord")})
    if (bar["status"] == "signup" and not bar["reminded"]
            and t - bar["full_at"] >= cfg["reminder_after_minutes"] * 60):
        bar["reminded"] = True
        n = len(entries(s))
        if n < cfg["reminder_below"]:
            text = fill(cfg, "reminder", euro=bar["euro"], count=n)
            say_chats(s, {c: text for c in ("twitch", "youtube", "tiktok")})
    d = s["draw"]
    if not d or bar["status"] != "drawing":
        return
    if d["status"] == "spinning" and t >= d["claim_from"]:
        d["status"] = "claim"
        text = fill(cfg, "winner", name=d["name"], euro=bar["euro"], secs=cfg["claim_seconds"])
        say_chats(s, {c: text for c in ("twitch", "youtube", "tiktok")})
    elif d["status"] == "claim" and t > d["claim_until"]:
        say_chats(s, {c: fill(cfg, "no_claim", name=d["name"]) for c in ("twitch", "youtube", "tiktok")})
        d["out"].append(d["winner"])
        spin(s, cfg, t)


def pace(bar):
    hours = bar["live_secs"] / 3600
    return bar["points"] / hours if hours >= 0.05 else None


def finish(s, cfg, t, winner):
    """The draw is over: the next bar starts at 0, a level up or down by pace."""
    bar = s["bar"]
    p = pace(bar)
    level = next_level(cfg, bar["level"], p, s["prev_pace"])
    s["history"].insert(0, {"n": bar["n"], "level": bar["level"], "euro": bar["euro"],
                            "pace": round(p) if p else None, "winner": winner, "at": t,
                            "entries": len(entries(s))})
    del s["history"][20:]
    if p is not None:
        s["prev_pace"] = p
    s["last_draw"] = copy.deepcopy(s["draw"])
    s["bar"] = new_bar(cfg, bar["n"] + 1, level, t)
    s["points"], s["signups"], s["draw"], s["feed"] = {}, {}, None, []


# ---------------------------------------------------------------- site logins

def session_acc(s, token):
    sess = s["sessions"].get(token or "")
    return sess.get("acc") if sess else None


def new_session(s, t):
    token = secrets.token_urlsafe(24)
    s["sessions"][token] = {"acc": None, "t": t}
    return token


def link(s, token, idkey, name, t):
    """A login (Twitch OAuth or a !login code) for this browser session: the
    identity joins the session's account, or becomes/opens its own."""
    remember(s, idkey, name)
    sess = s["sessions"].setdefault(token, {"acc": None, "t": t})
    acc = sess.get("acc")
    owner = s["index"].get(idkey)
    if acc and acc in s["accounts"]:
        if owner and owner != acc:  # it was on another account: move it here
            other = s["accounts"].get(owner)
            if other:
                other["ids"] = [i for i in other["ids"] if i != idkey]
                if not other["ids"]:
                    s["accounts"].pop(owner, None)
                    if other.get("discord") and not s["accounts"][acc].get("discord"):
                        s["accounts"][acc]["discord"] = other["discord"]
        if idkey not in s["accounts"][acc]["ids"]:
            s["accounts"][acc]["ids"].append(idkey)
    elif owner and owner in s["accounts"]:
        acc = owner
    else:
        acc = idkey
        s["accounts"][acc] = {"ids": [idkey], "discord": None, "created": t}
    s["index"][idkey] = acc
    sess["acc"] = acc
    sess["t"] = t
    return acc


def make_code(s, cfg, token, plat, t):
    for c, v in list(s["codes"].items()):
        if v["until"] < t or v["token"] == token:
            s["codes"].pop(c)
    while True:
        code = f"{secrets.randbelow(9000) + 1000}"
        if code not in s["codes"]:
            break
    s["codes"][code] = {"token": token, "platform": plat, "until": t + cfg["login_code_minutes"] * 60}
    return code


def use_code(s, cfg, plat, idkey, code, t):
    c = s["codes"].get(code)
    dest = CHATS[plat]
    if not c or c["until"] < t or c["platform"] != plat:
        say(s, dest, fill(cfg, "login_bad", name=name_of(s, idkey)))
        return "login_bad"
    s["codes"].pop(code)
    link(s, c["token"], idkey, None, t)
    say(s, dest, fill(cfg, "login_ok", name=name_of(s, idkey)))
    return "login_ok"


def clean(s, t):
    for tok, v in list(s["sessions"].items()):
        if t - v.get("t", 0) > 60 * 86400:
            s["sessions"].pop(tok)
    for c, v in list(s["codes"].items()):
        if v["until"] < t:
            s["codes"].pop(c)


# ---------------------------------------------------------------- what pages see

def public(s, cfg, t):
    """The site, overlay and dock: no ids, only shown names."""
    bar = s["bar"]
    board = {}
    for idkey in s["points"]:
        k = key_of(s, idkey)
        board[k] = tickets_of(s, cfg, k)
    top = sorted(board.items(), key=lambda kv: -kv[1])[:8]
    d = s["draw"] or (s.get("last_draw") if s.get("last_draw") and t - (s["last_draw"].get("spin_at") or 0) < 600 else None)
    wheel = [{"name": e["name"], "tickets": e["tickets"]} for e in entries(s)] if bar["status"] in ("signup", "drawing") else []
    prev = s["history"][0] if s["history"] else None
    p = pace(bar)
    return {
        "now": t, "enabled": bool(cfg.get("enabled")),
        "bar": {k: bar[k] for k in ("n", "level", "goal", "euro", "status", "full_at")} | {"points": int(bar["points"]),
            "closes_at": bar.get("closes_at"), "signup_closed": bool(bar.get("signup_closed"))},
        "pace": round(p) if p else None, "prev_pace": round(s["prev_pace"]) if s["prev_pace"] else None,
        "next_if_faster": level_info(cfg, bar["level"] + 1), "next_if_slower": level_info(cfg, bar["level"] - 1),
        "ladder": ladder(cfg), "people": len({key_of(s, i) for i in s["points"]}),
        "feed": [{"p": platform(f["id"]), "name": f["name"], "what": f["what"], "pts": f["pts"], "t": f["t"]}
                 for f in s["feed"][:12]],
        "board": [{"name": name_of(s, ids_of(s, k)[0]), "tickets": v} for k, v in top if v > 0],
        "signed_up": len(entries(s)), "tickets_in": sum(e["tickets"] for e in entries(s)),
        "refused": sum(1 for su in s["signups"].values() if su["status"] == "refused"),
        "wheel": wheel,
        "draw": None if not d else {k: d.get(k) for k in ("seq", "status", "name", "tickets", "spin_at", "claim_from", "claim_until")},
        "last": prev, "live": s["stream"]["live"],
        "last_draw": None if not s.get("last_draw") else {k: s["last_draw"].get(k) for k in ("seq", "status", "name", "spin_at")},
        "tiktok": {"likes": s["stream"]["tt_likes"], "like_goal": like_goal(cfg, s["stream"]["tt_like_goal"]),
                   "follows": s["stream"]["tt_follows"], "follow_goals_hit": s["stream"]["tt_follow_goal"]},
        "rates": cfg["rates"], "boosts": cfg["boosts"], "boost_cap": cfg["boost_cap"],
        "per_ticket": cfg["points_per_ticket"], "base_tickets": int(cfg.get("base_tickets", 0)),
    }


def me(s, cfg, token):
    acc = session_acc(s, token)
    if not acc or acc not in s["accounts"]:
        return {"logged_in": False}
    a = s["accounts"][acc]
    boosts, pct = boost_of(s, cfg, acc)
    parts = {}
    for i in a["ids"]:
        for what, v in s["points"].get(i, {}).get("parts", {}).items():
            parts[(what, platform(i))] = parts.get((what, platform(i)), 0) + v
    su = s["signups"].get(acc)
    disc = a.get("discord") or None
    return {"logged_in": True,
            "ids": [{"p": platform(i), "name": name_of(s, i)} for i in a["ids"]],
            "discord": {"name": disc["name"], "ping": bool(disc.get("ping"))} if disc else None,
            "points": int(points_of(s, acc)),
            "parts": [{"what": w, "p": p, "pts": int(v)} for (w, p), v in sorted(parts.items(), key=lambda kv: -kv[1])],
            "boosts": [{"label": l, "pct": p} for l, p in boosts], "boost": pct,
            "tickets": tickets_of(s, cfg, acc),
            "signup": None if not su else {"status": su["status"], "reason": su["reason"], "tickets": su["tickets"]},
            "winner": bool(s["draw"] and s["draw"].get("winner") == acc)}


# ---------------------------------------------------------------- the state file

class Store:
    """The state in one JSON file, changed under one lock (one server process)."""
    def __init__(self, path, cfg_path=CONFIG):
        self.path = pathlib.Path(path)
        self.cfg_path = cfg_path
        self.lock = threading.RLock()
        self._cfg, self._cfg_m = None, None
        self.state = None

    def cfg(self):
        m = os.path.getmtime(self.cfg_path)
        if m != self._cfg_m:
            self._cfg, self._cfg_m = load_config(self.cfg_path), m
        return self._cfg

    def load(self):
        if self.state is None:
            try:
                self.state = json.loads(self.path.read_text(encoding="utf-8"))
            except (FileNotFoundError, ValueError):
                self.state = fresh(self.cfg(), time.time())
        return self.state

    @contextlib.contextmanager
    def edit(self):
        with self.lock:
            s = self.load()
            yield s
            self.save()

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)
