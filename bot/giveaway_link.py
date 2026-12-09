"""Race Control's side of giveaway v2 (giveaway/server.py on the Hetzner server,
gremigaming.com/giveaway).

What this sends there (POST /giveaway/api/bot, Authorization: Bearer GIVEAWAY_BOT_KEY):
  chat     every Twitch and YouTube chat message (points, !giveaway, !login, the claim)
  sub      new subs, resubs and gift subs with their tier (the gifter gets the points)
  bits     cheers
  follow   Twitch follows
  watch    who is in Twitch chat's viewer list, every WATCH_EVERY seconds while live
  live     the stream started or ended (live time sets the level's pace)
  check    answers to the server's jobs: when someone followed on Twitch, and whether
           a YouTube viewer is subscribed ("yes", "no", or "private" when their
           subscriptions are hidden)
What comes back: chat messages for Twitch and YouTube, and those jobs.

Off until giveaway/config.json says "enabled": true (read live; "site" is the
address). The key is made from the Discord bot secret, which the site's server has
too. While it's off, the old weekly giveaway (bot/giveaway.py) keeps answering !giveaway.
Owner login scopes needed on top: bits:read, moderator:read:followers,
moderator:read:chatters (run the Twitch chat workflow with 'login-owner' again).
"""
import asyncio
import json
import logging
import os
import time

CONFIG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "giveaway", "config.json")
FLUSH_EVERY = 2      # seconds between sends (sooner when someone types a command)
WATCH_EVERY = 300    # seconds between viewer-list reads
log = logging.getLogger("race_control.giveaway_link")

ENABLED = False      # what the server said last time
_queue = []
_wake = None
_yt_channel = None


def settings():
    """(site address, key) while giveaway v2 is switched on, else None."""
    try:
        with open(CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return None
    secret = os.environ.get("DISCORD_BOT_TOKEN", "")
    if not cfg.get("enabled") or not cfg.get("site") or not secret:
        return None
    from giveaway.engine import derived_key
    return cfg["site"].rstrip("/"), derived_key(secret, "bot")


_on = {"t": 0.0, "v": None}


def on():
    if time.time() - _on["t"] > 30:
        _on["t"], _on["v"] = time.time(), settings()
    return _on["v"] is not None


def send(event):
    """Queue one event; a command or a chat line during the claim goes out right away."""
    if not on():
        return
    event.setdefault("t", time.time())
    _queue.append(event)
    del _queue[:-2000]
    if _wake is not None and event.get("type") == "chat" and str(event.get("text", "")).startswith("!"):
        _wake.set()


def handles(text):
    """True when giveaway v2 answers this chat line, so the old !giveaway timer stays quiet."""
    words = (text or "").strip().lower().split()
    return ENABLED and words[:1] in (["!giveaway"], ["!login"], ["!draw"])


# ---------------------------------------------------------------- hooks from the chat listeners

def twitch_chat(ev, text):
    owner = ev.get("chatter_user_id") and ev.get("chatter_user_id") == ev.get("broadcaster_user_id")
    if owner and (text or "").strip().lower() == "!draw":  # GreMi 9 Dec: the draw from his own chat
        send({"type": "draw"})
        return
    send({"type": "chat", "p": "tw", "uid": ev.get("chatter_user_id"),
          "name": ev.get("chatter_user_name") or ev.get("chatter_user_login"), "text": text})


def youtube_chat(author, text):
    send({"type": "chat", "p": "yt", "uid": author.get("channelId"),
          "name": (author.get("displayName") or "").lstrip("@"), "text": text})


def owner_event(kind, ev):
    """EventSub notifications on GreMi's own login (bot/twitch_chat.listen_subs)."""
    uid, name = ev.get("user_id"), ev.get("user_name") or ev.get("user_login")
    if kind == "channel.subscribe" and not ev.get("is_gift"):
        send({"type": "sub", "uid": uid, "name": name, "tier": ev.get("tier"), "count": 1})
    elif kind == "channel.subscription.message":
        send({"type": "sub", "uid": uid, "name": name, "tier": ev.get("tier"), "count": 1})
    elif kind == "channel.subscription.gift" and not ev.get("is_anonymous") and uid:
        send({"type": "sub", "uid": uid, "name": name, "tier": ev.get("tier"),
              "count": int(ev.get("total") or 1), "gift": True})
    elif kind == "channel.cheer" and not ev.get("is_anonymous") and uid:
        send({"type": "bits", "uid": uid, "name": name, "amount": int(ev.get("bits") or 0)})
    elif kind == "channel.follow":
        send({"type": "follow", "p": "tw", "uid": uid, "name": name})


OWNER_TYPES = [("channel.subscription.gift", "1"), ("channel.subscription.message", "1"),
               ("channel.cheer", "1"), ("channel.follow", "2")]


def owner_condition(kind, owner_id):
    if kind == "channel.follow":
        return {"broadcaster_user_id": owner_id, "moderator_user_id": owner_id}
    return {"broadcaster_user_id": owner_id}


# ---------------------------------------------------------------- jobs

async def follow_time(owner, uid):
    res = await owner.call("GET", "/channels/followers",
                           params={"broadcaster_id": owner.broadcaster, "user_id": uid})
    data = res.get("data") or []
    if not data:
        return 0
    import datetime as dt
    return dt.datetime.fromisoformat(data[0]["followed_at"].replace("Z", "+00:00")).timestamp()


async def youtube_sub(yt, uid):
    global _yt_channel
    if _yt_channel is None:
        res = await yt.call("GET", "/channels", params={"part": "id", "mine": "true"})
        _yt_channel = res["items"][0]["id"]
    try:
        res = await yt.call("GET", "/subscriptions", params={
            "part": "id", "channelId": uid, "forChannelId": _yt_channel, "maxResults": 1})
    except RuntimeError as e:
        if ": 403" in str(e):  # subscriptionForbidden: the viewer keeps subscriptions private
            return "private"
        raise
    return "yes" if res.get("items") else "no"


async def do_job(job):
    from bot import twitch_chat, youtube_chat
    if job.get("job") == "tw_follow":
        owner = twitch_chat.OWNER
        if owner is None or owner.me is None:
            return None
        answer = await follow_time(owner, job["uid"])
    elif job.get("job") == "yt_sub":
        yt = youtube_chat.YT
        if yt is None:
            return None
        answer = await youtube_sub(yt, job["uid"])
    else:
        return None
    return {"type": "check", "key": job["key"], "idkey": job["idkey"], "answer": answer}


# ---------------------------------------------------------------- loop

async def viewers(owner):
    out, after = [], None
    while True:
        params = {"broadcaster_id": owner.broadcaster, "moderator_id": owner.me["id"], "first": 1000}
        if after:
            params["after"] = after
        res = await owner.call("GET", "/chat/chatters", params=params)
        out += [(c["user_id"], c.get("user_name") or c.get("user_login")) for c in res.get("data", [])]
        after = (res.get("pagination") or {}).get("cursor")
        if not after or len(out) > 20000:
            return out


async def run():
    """Runs next to the Discord bot; never raises."""
    global _wake, ENABLED
    import aiohttp
    from bot import twitch_chat, youtube_chat
    _wake = asyncio.Event()
    was_live, watched, warned = None, time.time(), set()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as session:
        while True:
            if not on():  # switched off in giveaway/config.json: check again in a minute
                ENABLED, was_live = False, None
                _queue.clear()
                await asyncio.sleep(60)
                continue
            url, key = _on["v"]
            try:
                room, owner = twitch_chat.ROOM, twitch_chat.OWNER
                is_live = bool(room and room.live)
                if is_live != was_live:
                    send({"type": "live", "live": is_live})
                    was_live, watched = is_live, time.time()
                if ENABLED and is_live and owner and owner.me and time.time() - watched >= WATCH_EVERY:
                    minutes = (time.time() - watched) / 60
                    watched = time.time()
                    try:
                        send({"type": "watch", "viewers": await viewers(owner), "minutes": minutes})
                    except Exception as e:
                        if "chatters" not in warned:
                            warned.add("chatters")
                            await twitch_chat.report(f"giveaway: can't read who's watching ({e}); run the "
                                                     "Twitch chat workflow with 'login-owner' again")
                batch = _queue[:500]
                async with session.post(url + "/giveaway/api/bot", json={"events": batch},
                                        headers={"Authorization": f"Bearer {key}"}) as r:
                    res = await r.json(content_type=None)
                    if r.status != 200:
                        raise RuntimeError(f"giveaway server {r.status} {res}")
                del _queue[:len(batch)]
                if res.get("enabled") and not ENABLED:
                    was_live = None  # just switched on: tell the server whether we're live
                ENABLED = bool(res.get("enabled"))
                out = res.get("out") or {}
                for item in out.get("twitch", []):
                    if twitch_chat.SAY:
                        await twitch_chat.SAY(item["text"])
                for item in out.get("youtube", []):
                    if youtube_chat.YT is not None:
                        await youtube_chat.YT.say(item["text"])
                for job in out.get("jobs", []):
                    try:
                        answer = await do_job(job)
                    except Exception as e:
                        await twitch_chat.report(f"giveaway check failed ({job.get('job')}): {e}")
                        answer = None
                    if answer:
                        send(answer)
                        _wake.set()
            except Exception as e:
                log.warning("giveaway link: %s", e)
                if "server" not in warned:
                    warned.add("server")
                    await twitch_chat.report(f"giveaway link problem: {e}")
            _wake.clear()
            try:
                await asyncio.wait_for(_wake.wait(), FLUSH_EVERY if ENABLED else 30)
            except asyncio.TimeoutError:
                pass
