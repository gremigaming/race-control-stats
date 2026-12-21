"""Keeps the server in step with GreMi's Twitch schedule.

1. Discord events: one event per upcoming stream in the next 7 days. New streams
   get an event, changed ones are edited, removed or cancelled ones are deleted.
   Events Signupbot already made are taken over, not doubled.
2. The schedule picture in the Stream Schedule channel: one post per week
   (Monday to Sunday), edited whenever the schedule changes. A new week's post
   pings Notify Me; the very first post and all edits are silent. Older
   weeks' posts are deleted, so only the latest schedule stays.
3. Approval (GreMi 2026-11-15, after many reschedules): with SCHEDULE_APPROVER_ID
   set, a new week's post is first DMed to GreMi. It goes to the channel only
   after he reacts ✅ on the DM of the current version; a schedule change
   before that sends a new DM and marks the old one outdated. Once posted,
   edits stay automatic and silent.
4. Highlight videos (GreMi 2026-11-22): each stream's highlight video is shown
   on the picture in its own colour, without a title (that is only known after
   the stream). It comes out the day after the stream at 18:00 Amsterdam, or
   at the post_at of its "youtube-highlight-<stream date>" entry in
   bot/scheduled_posts.json once that is planned.
5. Change announcements (GreMi 2026-12-21): when a posted week changes (a
   stream added, moved, renamed or cancelled), a short "Schedule update" note
   with the changes pings Notify Me under the picture. The week's streams are
   kept in the picture's alt text, so the next run can see what changed.
   Notes are removed when the next week's picture goes up.
6. Week settings (bot/schedule_weeks.json, by the week's Monday): "theme"
   ("christmas") draws the picture in that theme, "highlights": false leaves
   the highlight videos off, "show_end": true shows when each stream ends,
   "hide_cancelled": true shows cancelled streams as offline days,
   "approved" records GreMi's OK given elsewhere (a Claude thread), so the
   approval DM is skipped for that week.

Called by update_stats.main() every run.
"""
import datetime
import hashlib
import json
import os
import urllib.parse
from zoneinfo import ZoneInfo

TZ = ZoneInfo(os.environ.get("SCHEDULE_TIMEZONE", "Europe/Amsterdam"))
SCHEDULE_CHANNEL_ID = os.environ.get("SCHEDULE_CHANNEL_ID", "")
NOTIFY_ROLE_ID = os.environ.get("NOTIFY_ROLE_ID", "")
APPROVER_ID = os.environ.get("SCHEDULE_APPROVER_ID", "")
APPROVE = "\u2705"
ASK_FROM_HOUR = 9  # Amsterdam time: the approval DM never goes out at night
CHANNEL_NAME = "GreMi_Gaming"
FILE_PREFIX = "stream-schedule-"
HEADER = "**\U0001F4C5  STREAM SCHEDULE  ·  {week}**"
NOTE_HEADER = "\U0001F504 **Schedule update**"
STATE_HEADER = "Stream schedule:"
STATE_FORMAT = "%a %d %b %H:%M"
TITLE_CUT = 50
DEFAULT_LENGTH = datetime.timedelta(hours=2)
WINDOW = datetime.timedelta(days=7)
HIGHLIGHT_AFTER_DAYS = 1  # highlight video the day after the stream ...
HIGHLIGHT_TIME = datetime.time(18, 0)  # ... at 18:00 Amsterdam
POSTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot",
                          "scheduled_posts.json")
WEEKS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot",
                          "schedule_weeks.json")
EXTERNAL = 3  # Discord event type for "somewhere else" (a link)
SCHEDULED = 1


def parse_time(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def iso(t):
    return t.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")


def twitch_url(login):
    return f"https://twitch.tv/{login.lower()}"


# ---------------------------------------------------------------- Twitch

def fetch_schedule(stats, since):
    """(segments, vacation) from Twitch, starting at `since`. Each segment has
    id, start, end, title, category, cancelled. vacation is (start, end) or None."""
    headers = stats.twitch_headers()
    if headers is None:
        return None, None
    users = stats.http("GET", "https://api.twitch.tv/helix/users?login="
                       + urllib.parse.quote(stats.TWITCH_LOGIN), headers).get("data", [])
    if not users:
        raise RuntimeError("Twitch user not found, check TWITCH_LOGIN")
    url = ("https://api.twitch.tv/helix/schedule?first=25&broadcaster_id=" + users[0]["id"]
           + "&start_time=" + urllib.parse.quote(iso(since)))
    try:
        data = stats.http("GET", url, headers).get("data") or {}
    except RuntimeError as e:
        if " 404 " in str(e):  # no schedule at all on Twitch
            return [], None
        if " 400 " not in str(e):
            raise
        # Twitch didn't take the start of the week: ask from now instead
        data = stats.http("GET", url.split("&start_time=")[0], headers).get("data") or {}
    segments = []
    for seg in data.get("segments") or []:
        start = parse_time(seg["start_time"])
        end = parse_time(seg["end_time"]) if seg.get("end_time") else start + DEFAULT_LENGTH
        segments.append({"id": seg["id"], "start": start, "end": end,
                         "title": (seg.get("title") or "").strip() or "Live on Twitch",
                         "category": (seg.get("category") or {}).get("name") or "",
                         "cancelled": bool(seg.get("canceled_until"))})
    vac = data.get("vacation")
    vacation = (parse_time(vac["start_time"]), parse_time(vac["end_time"])) if vac else None
    return segments, vacation


# ---------------------------------------------------------------- events

def event_body(seg, login):
    desc = f"Live on Twitch: {twitch_url(login)}"
    if seg["category"]:
        desc = f"{seg['category']}\n{desc}"
    return {"name": seg["title"][:100], "description": desc[:1000],
            "scheduled_start_time": iso(seg["start"]), "scheduled_end_time": iso(seg["end"])}


def plan_events(events, segments, login, me, now):
    """What to change so there is exactly one event per upcoming stream.

    Only touches events that link to the Twitch channel and haven't started.
    Returns [("create", seg), ("edit", event, seg, changes), ("delete", event)].
    """
    url = twitch_url(login)
    ours = [e for e in events
            if e.get("entity_type") == EXTERNAL and e.get("status") == SCHEDULED
            and ((e.get("entity_metadata") or {}).get("location") or "").lower().rstrip("/") == url
            and parse_time(e["scheduled_start_time"]) > now]
    # Signupbot's events first (it would make a new one if its own disappeared),
    # then the oldest
    ours.sort(key=lambda e: (e.get("creator_id") == me, int(e["id"])))
    wanted = sorted((s for s in segments if not s["cancelled"]
                     and now < s["start"] <= now + WINDOW), key=lambda s: s["start"])

    pairs, free = [], list(ours)
    rest = []
    for seg in wanted:  # same start time: the same stream
        match = next((e for e in free if parse_time(e["scheduled_start_time"]) == seg["start"]), None)
        if match:
            free.remove(match)
            pairs.append((match, seg))
        else:
            rest.append(seg)
    actions = []
    for seg in rest:  # same title at a new time: the stream moved
        match = next((e for e in free if e.get("name") == seg["title"][:100]), None)
        if match:
            free.remove(match)
            pairs.append((match, seg))
        else:
            actions.append(("create", seg))
    for event, seg in pairs:
        body = event_body(seg, login)
        changes = {}
        for k, v in body.items():
            have = event.get(k) or ""
            if k.startswith("scheduled_"):
                same = have and parse_time(have) == parse_time(v)
            else:
                same = have == v
            if not same:
                changes[k] = v
        if changes:
            actions.append(("edit", event, seg, changes))
    for event in free:
        if parse_time(event["scheduled_start_time"]) <= now + WINDOW:
            actions.append(("delete", event))
    return actions


def sync_events(stats, segments, now):
    login = stats.TWITCH_LOGIN
    me = stats.discord("GET", "/users/@me")["id"]
    events = stats.discord("GET", f"/guilds/{stats.GUILD_ID}/scheduled-events")
    actions = plan_events(events, segments, login, me, now)
    for action in actions:
        if action[0] == "create":
            seg = action[1]
            body = event_body(seg, login)
            body.update({"privacy_level": 2, "entity_type": EXTERNAL,
                         "entity_metadata": {"location": twitch_url(login)}})
            made = stats.discord("POST", f"/guilds/{stats.GUILD_ID}/scheduled-events", body)
            print(f"event created: {seg['title']} at {iso(seg['start'])} ({made.get('id')})")
        elif action[0] == "edit":
            event, seg, changes = action[1:]
            stats.discord("PATCH", f"/guilds/{stats.GUILD_ID}/scheduled-events/{event['id']}",
                          changes)
            print(f"event updated: {seg['title']} ({', '.join(changes)})")
        else:
            event = action[1]
            stats.discord("DELETE", f"/guilds/{stats.GUILD_ID}/scheduled-events/{event['id']}")
            print(f"event deleted: {event.get('name')} (no longer on Twitch)")
    if not actions:
        print("unchanged: stream events")


# ---------------------------------------------------------------- picture

def week_start(now):
    local = now.astimezone(TZ)
    monday = local.date() - datetime.timedelta(days=local.weekday())
    return monday, datetime.datetime.combine(monday, datetime.time(), TZ)


def week_label(monday):
    sunday = monday + datetime.timedelta(days=6)
    if monday.month == sunday.month:
        return f"{monday.day} - {sunday.day} {sunday.strftime('%b')}"
    return f"{monday.day} {monday.strftime('%b')} - {sunday.day} {sunday.strftime('%b')}"


def tz_label(when):
    offset = when.astimezone(TZ).utcoffset()
    hours = int(offset.total_seconds() // 3600)
    return f"GMT{hours:+d}" if hours else "GMT"


def planned_highlights():
    """{stream date: release time} from the highlight posts already planned in
    bot/scheduled_posts.json ("youtube-highlight-2026-11-20", post_at local)."""
    try:
        with open(POSTS_FILE, encoding="utf-8") as fh:
            posts = json.load(fh).get("posts", [])
    except (OSError, ValueError):
        return {}
    out = {}
    for p in posts:
        key = p.get("key") or ""
        if not key.startswith("youtube-highlight-"):
            continue
        try:
            day = datetime.date.fromisoformat(key[len("youtube-highlight-"):])
            when = datetime.datetime.strptime(p["post_at"], "%Y-%m-%d %H:%M").replace(tzinfo=TZ)
        except (KeyError, ValueError):
            continue
        out[day] = when
    return out


def week_settings(monday):
    """This week's entry in bot/schedule_weeks.json, or {}."""
    try:
        with open(WEEKS_FILE, encoding="utf-8") as fh:
            return json.load(fh).get("weeks", {}).get(monday.isoformat()) or {}
    except (OSError, ValueError):
        return {}


def highlight_times(segments, planned=None):
    """When each stream's highlight video comes out: one per stream day that
    isn't cancelled, sorted."""
    planned = planned if planned is not None else planned_highlights()
    days = sorted({s["start"].astimezone(TZ).date() for s in segments if not s["cancelled"]})
    out = []
    for day in days:
        when = planned.get(day) or datetime.datetime.combine(
            day + datetime.timedelta(days=HIGHLIGHT_AFTER_DAYS), HIGHLIGHT_TIME, TZ)
        out.append(when)
    return out


def week_days(monday, segments, vacation, videos=(), show_end=False):
    """Seven (date, [stream]) pairs for the picture, Monday first. videos are
    highlight video release times; they become {"video": True, "time": ...}
    entries next to the streams."""
    days = []
    for i in range(7):
        day = monday + datetime.timedelta(days=i)
        items = [(s["start"], {"time": s["start"].astimezone(TZ).strftime("%H:%M"),
                               "title": s["title"], "category": s["category"],
                               "cancelled": s["cancelled"],
                               **({"end": s["end"].astimezone(TZ).strftime("%H:%M")}
                                  if show_end and s.get("end") else {})})
                 for s in segments if s["start"].astimezone(TZ).date() == day]
        items += [(v, {"time": v.astimezone(TZ).strftime("%H:%M"), "video": True})
                  for v in videos if v.astimezone(TZ).date() == day]
        streams = [entry for _, entry in sorted(items, key=lambda x: x[0])]
        if vacation and not any(not e.get("video") for e in streams):
            noon = datetime.datetime.combine(day, datetime.time(12), TZ)
            if vacation[0] <= noon <= vacation[1]:
                streams = [{"vacation": True}] + streams
        days.append((day, streams))
    return days


def fingerprint(days, today, theme=None):
    import schedule_image
    data = [schedule_image.LAYOUT, today.isoformat(), *([theme] if theme else []),
            [(d.isoformat(), s) for d, s in days]]
    return hashlib.sha1(json.dumps(data, sort_keys=True).encode()).hexdigest()[:12]


def schedule_key(days):
    """Fingerprint of the streams only (not today's date), for approvals."""
    data = [(d.isoformat(), s) for d, s in days]
    return hashlib.sha1(json.dumps(data, sort_keys=True).encode()).hexdigest()[:12]


def check_approval(stats, monday, approve_name):
    """(dm channel id, state, newest approval DM for this week or None).
    state: "approved" (GreMi's ✅ on this exact version), "pending" (this
    version sent, no ✅ yet) or "missing" (not sent, or the schedule changed)."""
    channel = stats.discord("POST", "/users/@me/channels", {"recipient_id": APPROVER_ID})["id"]
    me = stats.discord("GET", "/users/@me")["id"]
    prefix = f"{FILE_PREFIX}{monday.isoformat()}-approve-"
    for m in stats.discord("GET", f"/channels/{channel}/messages?limit=20"):  # newest first
        files = [a.get("filename", "") for a in m.get("attachments", [])]
        if m["author"]["id"] != me or not any(f.startswith(prefix) for f in files):
            continue
        if approve_name not in files:
            return channel, "missing", m
        users = stats.discord("GET", f"/channels/{channel}/messages/{m['id']}/reactions/"
                              + urllib.parse.quote(APPROVE))
        ok = any(u.get("id") == APPROVER_ID for u in users or [])
        return channel, ("approved" if ok else "pending"), m
    return channel, "missing", None


def ask_approval(stats, channel, outdated, approve_name, picture, week):
    import socials_board
    if outdated:
        stats.discord("PATCH", f"/channels/{channel}/messages/{outdated['id']}",
                      {"content": "~~" + outdated.get("content", "").split("\n")[0]
                       + "~~\nOutdated: the schedule changed, see the newer version below."})
    text = (f"\U0001F4C5 **Stream schedule {week}** is ready.\n"
            f"React {APPROVE} and I'll post it in <#{SCHEDULE_CHANNEL_ID}> with the Notify Me ping.\n"
            "Want changes? Ask Claude to change Twitch first; I'll DM you the new version.")
    msg = socials_board.send(stats, "POST", f"/channels/{channel}/messages",
                             {"content": text, "attachments": [{"id": 0, "filename": approve_name}],
                              "allowed_mentions": {"parse": []}}, [(approve_name, picture)])
    if msg.get("id"):
        stats.discord("PUT", f"/channels/{channel}/messages/{msg['id']}/reactions/"
                      + urllib.parse.quote(APPROVE) + "/@me")
    print("waiting:   stream schedule sent to GreMi for approval")


# ---------------------------------------------------------------- changes

def week_state(segments):
    """The week's streams as the picture's alt text: one "Tue 22 Dec 15:00 |
    title" line each, cancelled ones left out."""
    lines = [f"{s['start'].astimezone(TZ).strftime(STATE_FORMAT)} | {s['title'][:TITLE_CUT]}"
             for s in sorted(segments, key=lambda s: s["start"]) if not s["cancelled"]]
    return "\n".join([STATE_HEADER] + (lines or ["no streams"]))[:1024]


def read_state(text, monday):
    """[(start, title)] from week_state's text, or None if it isn't one."""
    lines = (text or "").split("\n")
    if not lines or lines[0] != STATE_HEADER:
        return None
    out = []
    for line in lines[1:]:
        when, _, title = line.partition(" | ")
        try:
            t = datetime.datetime.strptime(f"{monday.year} {when}", "%Y " + STATE_FORMAT)
        except ValueError:
            continue
        if t.date() < monday - datetime.timedelta(days=1):  # week over new year
            t = t.replace(year=t.year + 1)
        out.append((t.replace(tzinfo=TZ), title))
    return out


def changes(old, new, now):
    """Lines for the update note: what happened to the upcoming streams."""
    def when(t):
        return t.astimezone(TZ).strftime("%a %d %b %H:%M")
    new_now = [(t, title) for t, title in new if t > now]
    gone = [x for x in old if x[0] > now and x not in new_now]
    came = [x for x in new_now if x not in old]
    out = []
    for t, title in list(gone):  # same title, other time: moved
        to = next((x for x in came if x[1] == title), None)
        if to:
            gone.remove((t, title))
            came.remove(to)
            out.append((to[0], f"\U0001F552 **{title}** moved: {when(t)} \u2192 {when(to[0])}"))
    for t, title in list(gone):  # same time, other title: renamed
        to = next((x for x in came if x[0] == t), None)
        if to:
            gone.remove((t, title))
            came.remove(to)
            out.append((t, f"\u270F\uFE0F {when(t)}: now **{to[1]}**"))
    out += [(t, f"\u274C {when(t)} **{title}** cancelled") for t, title in gone]
    out += [(t, f"\u2795 {when(t)} **{title}** added") for t, title in came]
    return [line for _, line in sorted(out, key=lambda x: x[0])]


def announce(stats, lines, now):
    text = "\n".join([NOTE_HEADER] + lines)
    text += f"\n-# Times in {tz_label(now)} · events are updated too"
    message = {"content": text, "allowed_mentions": {"parse": []}}
    if NOTIFY_ROLE_ID:
        message["content"] += f"\n<@&{NOTIFY_ROLE_ID}>"
        message["allowed_mentions"] = {"roles": [NOTIFY_ROLE_ID]}
    stats.discord("POST", f"/channels/{SCHEDULE_CHANNEL_ID}/messages", message)
    print(f"announced: stream schedule change ({len(lines)})")


def find_notes(stats):
    me = stats.discord("GET", "/users/@me")["id"]
    msgs = stats.discord("GET", f"/channels/{SCHEDULE_CHANNEL_ID}/messages?limit=50")
    return [m for m in msgs if m["author"]["id"] == me
            and (m.get("content") or "").startswith(NOTE_HEADER)]


def find_posts(stats):
    """Race Control's schedule posts in the channel, newest first."""
    me = stats.discord("GET", "/users/@me")["id"]
    msgs = stats.discord("GET", f"/channels/{SCHEDULE_CHANNEL_ID}/messages?limit=50")
    return [m for m in msgs if m["author"]["id"] == me
            and any(a.get("filename", "").startswith(FILE_PREFIX)
                    for a in m.get("attachments", []))]


def update_picture(stats, segments, vacation, now, videos=()):
    import schedule_image
    import socials_board
    monday, _ = week_start(now)
    today = now.astimezone(TZ).date()
    week = week_label(monday)
    settings = week_settings(monday)
    theme = settings.get("theme")
    state = week_state(segments)
    if settings.get("hide_cancelled"):
        segments = [s for s in segments if not s["cancelled"]]
    days = week_days(monday, segments, vacation, videos, settings.get("show_end", False))
    name = f"{FILE_PREFIX}{monday.isoformat()}-{fingerprint(days, today, theme)}.png"
    posts = find_posts(stats)
    this_week = next((m for m in posts if any(
        a["filename"].startswith(f"{FILE_PREFIX}{monday.isoformat()}-")
        for a in m.get("attachments", []))), None)
    if this_week and any(a["filename"] == name for a in this_week["attachments"]):
        print("unchanged: stream schedule picture")
        delete_old(stats, posts, this_week)
        return
    new_week = bool(posts and not this_week and NOTIFY_ROLE_ID)
    if new_week and APPROVER_ID and not settings.get("approved"):
        if now.astimezone(TZ).hour < ASK_FROM_HOUR:  # no DM in the night
            print("waiting:   stream schedule approval DM goes out from 09:00")
            return
        approve_name = f"{FILE_PREFIX}{monday.isoformat()}-approve-{schedule_key(days)}.png"
        channel, state, dm = check_approval(stats, monday, approve_name)
        if state == "pending":
            print("waiting:   stream schedule approval")
            return
        if state == "missing":
            picture = schedule_image.render(days, today, tz_label(now), CHANNEL_NAME, week,
                                             theme)
            ask_approval(stats, channel, dm, approve_name, picture, week)
            return
    picture = schedule_image.render(days, today, tz_label(now), CHANNEL_NAME, week, theme)
    content = HEADER.format(week=week.upper())
    content += f"\n-# Times in {tz_label(now)} · updates automatically from Twitch"
    message = {"content": content,
               "attachments": [{"id": 0, "filename": name, "description": state}],
               "allowed_mentions": {"parse": []}}
    if this_week:
        message["content"] = this_week["content"]  # keep the ping line as it was
        socials_board.send(stats, "PATCH",
                           f"/channels/{SCHEDULE_CHANNEL_ID}/messages/{this_week['id']}",
                           message, [(name, picture)])
        print("updated:   stream schedule picture")
        delete_old(stats, posts, this_week)
        old = read_state(this_week["attachments"][0].get("description"), monday)
        if old is not None:  # pictures from before 21 Dec 2026 have no state yet
            lines = changes(old, read_state(state, monday), now)
            if lines:
                announce(stats, lines, now)
        return
    if new_week:  # a new week, and not the very first post
        message["content"] += f"\n<@&{NOTIFY_ROLE_ID}>"
        message["allowed_mentions"] = {"roles": [NOTIFY_ROLE_ID]}
    msg = socials_board.send(stats, "POST", f"/channels/{SCHEDULE_CHANNEL_ID}/messages",
                             message, [(name, picture)])
    print(f"posted:    stream schedule picture {msg.get('id')}")
    delete_old(stats, posts, msg)
    for note in find_notes(stats):  # last week's update notes
        stats.discord("DELETE", f"/channels/{SCHEDULE_CHANNEL_ID}/messages/{note['id']}")
        print(f"deleted:   old schedule update note {note['id']}")


def delete_old(stats, posts, keep):
    """Removes earlier weeks' schedule posts so only the latest one stays."""
    for m in posts:
        if m["id"] != keep.get("id"):
            stats.discord("DELETE", f"/channels/{SCHEDULE_CHANNEL_ID}/messages/{m['id']}")
            print(f"deleted:   old stream schedule picture {m['id']}")


# ---------------------------------------------------------------- entry

def update(stats, now=None):
    now = now or datetime.datetime.now(datetime.timezone.utc)
    _, since = week_start(now)
    # from the Sunday before: its stream's highlight video comes out this Monday
    segments, vacation = fetch_schedule(stats, since - datetime.timedelta(days=1))
    if segments is None:
        print("stream schedule: Twitch isn't configured, skipping")
        return
    sync_events(stats, segments, now)
    if not SCHEDULE_CHANNEL_ID:
        return
    try:
        import schedule_image  # noqa: F401  (needs Pillow)
    except ImportError:
        print("stream schedule picture: Pillow missing, skipping")
        return
    # the week's streams only (Twitch also sends next week's)
    monday, start = week_start(now)
    end = start + datetime.timedelta(days=7)
    videos = [v for v in highlight_times(segments) if start <= v < end]
    if week_settings(monday).get("highlights") is False:
        videos = []
    update_picture(stats, [s for s in segments if start <= s["start"] < end], vacation, now,
                   videos)
