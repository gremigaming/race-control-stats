"""Edits GreMi's Twitch schedule (run by the "Twitch schedule" workflow).

Needs a user login with the channel:manage:schedule permission, made once:
  login-start   asks Twitch for a code; GreMi enters it at twitch.tv/activate
  login-finish  waits for that approval and writes the refresh token to
                TWITCH_REFRESH_TOKEN_OUT, which the workflow saves as the
                TWITCH_REFRESH_TOKEN secret
After that:
  run '<json>'  one change, for example
    {"action": "list"}
    {"action": "add", "start": "2026-10-12 20:00", "duration": 120,
     "title": "F1 league night", "category": "F1 25", "recurring": false}
    {"action": "edit", "id": "<segment id>", "start": "...", "title": "..."}
    {"action": "cancel", "id": "<segment id>"}   (or "uncancel")
    {"action": "delete", "id": "<segment id>"}
    {"action": "vacation", "start": "2026-10-20 00:00", "end": "2026-10-27 00:00"}
    {"action": "vacation-off"}
    {"action": "week", "streams": [{"start": "2026-12-22 15:00", "duration": 120,
     "title": "F1 26 LOBBIES", "category": "F1 25"}, ...], "dry_run": true}
        Makes that Monday-Sunday week on Twitch exactly this list: matching
        streams stay, changed ones are edited (a weekly one gets a one-off
        replacement, so other weeks keep it), the rest of the week is
        cancelled or deleted. "week": "2026-12-21" picks the week when the
        list is empty (no streams that week). dry_run only prints the plan.
  Times are Europe/Amsterdam unless "timezone" says otherwise. After a change
  the Discord events, schedule picture and update note follow within minutes
  (the workflow starts the stats run).
Never prints tokens.
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

CLIENT_ID = os.environ.get("TWITCH_CLIENT_ID", "")
CLIENT_SECRET = os.environ.get("TWITCH_CLIENT_SECRET", "")
LOGIN = os.environ.get("TWITCH_LOGIN", "")
REFRESH_TOKEN = os.environ.get("TWITCH_REFRESH_TOKEN", "")
OUT = os.environ.get("TWITCH_REFRESH_TOKEN_OUT", "")
GITHUB_OUTPUT = os.environ.get("GITHUB_OUTPUT", "")
SCOPE = os.environ.get("TWITCH_SCOPES") or "channel:manage:schedule"
HELIX = "https://api.twitch.tv/helix"
DEFAULT_TZ = "Europe/Amsterdam"


def request(method, url, data=None, headers=None, form=False):
    """(status, json body). Never raises on an HTTP error status."""
    headers = dict(headers or {})
    body = None
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"message": raw[:200].decode(errors="replace")}


def save_refresh(token):
    if token and token != REFRESH_TOKEN and OUT:
        with open(OUT, "w", encoding="utf-8") as f:
            f.write(token)


# ---------------------------------------------------------------- login

def login_start():
    status, res = request("POST", "https://id.twitch.tv/oauth2/device",
                          {"client_id": CLIENT_ID, "scopes": SCOPE}, form=True)
    if status != 200:
        sys.exit(f"Twitch refused the login request: {status} {res.get('message', '')}")
    print(f"Open {res['verification_uri']} as {LOGIN or 'the channel owner'} "
          f"and enter the code {res['user_code']}")
    print(f"The code works for {res['expires_in'] // 60} minutes.")
    if GITHUB_OUTPUT:
        with open(GITHUB_OUTPUT, "a", encoding="utf-8") as f:
            f.write(f"device_code={res['device_code']}\n")
            f.write(f"interval={res.get('interval', 5)}\n")
            f.write(f"expires_in={res['expires_in']}\n")


def login_finish(device_code, interval=5, expires_in=1800):
    deadline = time.time() + int(expires_in)
    while time.time() < deadline:
        time.sleep(int(interval))
        status, res = request("POST", "https://id.twitch.tv/oauth2/token", {
            "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "scopes": SCOPE,
            "device_code": device_code,
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
        }, form=True)
        if status == 200:
            save_refresh(res["refresh_token"])
            check = user_headers(res["access_token"])
            print(f"Approved by {whoami(check)['display_name']}. Saved the login.")
            return
        message = str(res.get("message", ""))
        if "authorization_pending" in message:
            continue
        if "slow_down" in message:
            interval = int(interval) + 5
            continue
        sys.exit(f"Login failed: {status} {message}")
    sys.exit("The code expired before it was approved. Run the workflow again.")


# ---------------------------------------------------------------- schedule

def user_headers(access_token):
    return {"Client-Id": CLIENT_ID, "Authorization": f"Bearer {access_token}"}


def whoami(headers):
    status, res = request("GET", HELIX + "/users", headers=headers)
    if status != 200 or not res.get("data"):
        sys.exit(f"Could not read the Twitch account: {status} {res.get('message', '')}")
    return res["data"][0]


def access():
    if not REFRESH_TOKEN:
        sys.exit("No Twitch login yet: run the workflow with 'login' first.")
    status, res = request("POST", "https://id.twitch.tv/oauth2/token", {
        "client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
        "grant_type": "refresh_token", "refresh_token": REFRESH_TOKEN,
    }, form=True)
    if status != 200:
        sys.exit(f"Twitch login expired or was removed ({res.get('message', status)}), "
                 "run the workflow with 'login' again.")
    save_refresh(res.get("refresh_token"))
    return user_headers(res["access_token"])


def to_utc(text, tz):
    """'2026-10-12 20:00' in tz (or a full ISO time) -> RFC3339 UTC."""
    t = dt.datetime.fromisoformat(text.strip().replace(" ", "T").replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=ZoneInfo(tz))
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def category_id(headers, name):
    status, res = request("GET", HELIX + "/search/categories?first=5&query="
                          + urllib.parse.quote(name), headers=headers)
    found = res.get("data", []) if status == 200 else []
    exact = [c for c in found if c["name"].lower() == name.lower()]
    if not (exact or found):
        sys.exit(f"No Twitch category called {name!r}")
    pick = (exact or found)[0]
    print(f"Category: {pick['name']}")
    return pick["id"]


def show(segments, tz):
    zone = ZoneInfo(tz)
    for s in segments:
        start = dt.datetime.fromisoformat(s["start_time"].replace("Z", "+00:00")).astimezone(zone)
        end = dt.datetime.fromisoformat(s["end_time"].replace("Z", "+00:00")).astimezone(zone) \
            if s.get("end_time") else None
        flags = (" [cancelled]" if s.get("canceled_until") else "") + \
                (" [weekly]" if s.get("is_recurring") else "")
        cat = (s.get("category") or {}).get("name", "")
        print(f"{start:%a %d %b %H:%M}" + (f"-{end:%H:%M}" if end else "")
              + f"  {s.get('title') or '(no title)'}  {cat}{flags}  id={s['id']}")


def plan_week(have, wanted):
    """What to do so the week on Twitch is exactly `wanted`.

    have: Twitch segments in the week (start_time, end_time, title, category,
    is_recurring, canceled_until, id). wanted: {"start" (UTC RFC3339), "duration"
    (minutes), "title", "category" (optional)}. Returns a list of
    ("keep"|"uncancel"|"edit"|"add"|"cancel"|"delete", segment or None, wanted
    or None, edit body or None)."""
    def minutes(seg):
        if not seg.get("end_time"):
            return None
        a = dt.datetime.fromisoformat(seg["start_time"].replace("Z", "+00:00"))
        b = dt.datetime.fromisoformat(seg["end_time"].replace("Z", "+00:00"))
        return int((b - a).total_seconds() // 60)

    def same_time(seg, w):
        return to_utc(seg["start_time"], "UTC") == w["start"]

    def diff(seg, w):
        body = {}
        if not same_time(seg, w):
            body["start_time"] = w["start"]
        if minutes(seg) != w["duration"]:
            body["duration"] = str(w["duration"])
        if (seg.get("title") or "") != w["title"]:
            body["title"] = w["title"]
        cat = (seg.get("category") or {}).get("name") or ""
        if w.get("category") and cat.lower() != w["category"].lower():
            body["category"] = w["category"]
        return body

    free, plan = list(have), []
    pairs, rest = [], []
    for w in wanted:  # same start: the same stream
        seg = next((s for s in free if same_time(s, w)), None)
        if seg:
            free.remove(seg)
            pairs.append((seg, w))
        else:
            rest.append(w)
    for w in rest:  # same title at another time: moved (one-offs only)
        seg = next((s for s in free if s.get("title") == w["title"]
                    and not s.get("is_recurring")), None)
        if seg:
            free.remove(seg)
            pairs.append((seg, w))
        else:
            plan.append(("add", None, w, None))
    for seg, w in pairs:
        body = diff(seg, w)
        if seg.get("canceled_until") and not body:
            plan.append(("uncancel", seg, w, None))
        elif not body:
            plan.append(("keep", seg, w, None))
        elif seg.get("is_recurring"):  # an edit would change every week
            if not seg.get("canceled_until"):
                plan.append(("cancel", seg, None, None))
            plan.append(("add", None, w, None))
        else:
            if seg.get("canceled_until"):
                plan.append(("uncancel", seg, w, None))
            plan.append(("edit", seg, w, body))
    for seg in free:
        if seg.get("is_recurring"):
            if not seg.get("canceled_until"):
                plan.append(("cancel", seg, None, None))
        else:
            plan.append(("delete", seg, None, None))
    return plan


def run_week(cmd, headers, bid, tz):
    zone = ZoneInfo(tz)
    wanted = []
    for w in cmd.get("streams") or []:
        wanted.append({"start": to_utc(w["start"], tz), "duration": int(w.get("duration", 120)),
                       "title": (w.get("title") or "")[:140], "category": w.get("category") or ""})
    first = cmd.get("week") or (min(w["start"] for w in wanted) if wanted else None)
    if not first:
        sys.exit('Give "streams", or "week" for a week without streams')
    day = dt.datetime.fromisoformat(first.replace("Z", "+00:00"))
    day = (day.astimezone(zone) if day.tzinfo else day.replace(tzinfo=zone)).date()
    monday = day - dt.timedelta(days=day.weekday())
    start = dt.datetime.combine(monday, dt.time(), zone)
    end = start + dt.timedelta(days=7)
    for w in wanted:
        t = dt.datetime.fromisoformat(w["start"].replace("Z", "+00:00"))
        if not start <= t < end:
            sys.exit(f"{w['title']!r} is not in the week of {monday}")
    status, res = request("GET", f"{HELIX}/schedule?first=25&broadcaster_id={bid}&start_time="
                          + urllib.parse.quote(to_utc(start.isoformat(), tz)), headers=headers)
    segs = ((res.get("data") or {}).get("segments") or []) if status == 200 else []
    if status not in (200, 404):
        sys.exit(f"Twitch said no: {status} {res.get('message', '')}")
    have = [s for s in segs if start <= dt.datetime.fromisoformat(
        s["start_time"].replace("Z", "+00:00")) < end]
    plan = plan_week(have, wanted)
    base = f"{HELIX}/schedule/segment?broadcaster_id={bid}"
    changed = False
    for kind, seg, w, body in plan:
        name = (w or {}).get("title") or seg.get("title")
        when = (w or {}).get("start") or seg["start_time"]
        when = dt.datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone(zone)
        print(f"{kind:9} {when:%a %d %b %H:%M}  {name}")
        if kind == "keep" or cmd.get("dry_run"):
            continue
        changed = True
        if kind == "add":
            add = {"start_time": w["start"], "timezone": tz, "duration": str(w["duration"]),
                   "title": w["title"], "is_recurring": False}
            if w["category"]:
                add["category_id"] = category_id(headers, w["category"])
            status, res = request("POST", base, add, headers)
        elif kind == "edit":
            body = dict(body)
            if "category" in body:
                body["category_id"] = category_id(headers, body.pop("category"))
            if "start_time" in body:
                body["timezone"] = tz
            status, res = request("PATCH", f"{base}&id={urllib.parse.quote(seg['id'])}", body, headers)
        elif kind in ("cancel", "uncancel"):
            status, res = request("PATCH", f"{base}&id={urllib.parse.quote(seg['id'])}",
                                  {"is_canceled": kind == "cancel"}, headers)
        else:
            status, res = request("DELETE", f"{base}&id={urllib.parse.quote(seg['id'])}",
                                  headers=headers)
        if status not in (200, 204):
            sys.exit(f"Twitch said no to {kind} {name!r}: {status} {res.get('message', '')}")
    print("Dry run: nothing changed." if cmd.get("dry_run") else f"Done: week of {monday}")
    return changed


def mark_changed():
    if GITHUB_OUTPUT:
        with open(GITHUB_OUTPUT, "a", encoding="utf-8") as fh:
            fh.write("changed=true\n")


def run(cmd):
    tz = cmd.get("timezone", DEFAULT_TZ)
    headers = access()
    me = whoami(headers)
    bid = me["id"]
    action = cmd.get("action", "list")
    base = f"{HELIX}/schedule/segment?broadcaster_id={bid}"

    if action == "week":
        if run_week(cmd, headers, bid, tz):
            mark_changed()
        return

    if action == "list":
        status, res = request("GET", f"{HELIX}/schedule?first=25&broadcaster_id={bid}", headers=headers)
        if status == 404:
            print("The schedule is empty.")
            return
        data = res.get("data") or {}
        if data.get("vacation"):
            print(f"Vacation: {data['vacation']['start_time']} to {data['vacation']['end_time']}")
        show(data.get("segments") or [], tz)
        return

    if action in ("add", "edit"):
        body = {}
        if "start" in cmd:
            body["start_time"] = to_utc(cmd["start"], tz)
            body["timezone"] = tz
        if "duration" in cmd:
            body["duration"] = str(int(cmd["duration"]))
        if "title" in cmd:
            body["title"] = cmd["title"][:140]
        if cmd.get("category"):
            body["category_id"] = category_id(headers, cmd["category"])
        if action == "add":
            body.setdefault("timezone", tz)
            body["is_recurring"] = bool(cmd.get("recurring", False))
            status, res = request("POST", base, body, headers)
        else:
            status, res = request("PATCH", f"{base}&id={urllib.parse.quote(cmd['id'])}", body, headers)
    elif action in ("cancel", "uncancel"):
        status, res = request("PATCH", f"{base}&id={urllib.parse.quote(cmd['id'])}",
                              {"is_canceled": action == "cancel"}, headers)
    elif action == "delete":
        status, res = request("DELETE", f"{base}&id={urllib.parse.quote(cmd['id'])}", headers=headers)
    elif action in ("vacation", "vacation-off"):
        q = {"broadcaster_id": bid, "is_vacation_enabled": str(action == "vacation").lower()}
        if action == "vacation":
            q.update(vacation_start_time=to_utc(cmd["start"], tz),
                     vacation_end_time=to_utc(cmd["end"], tz), timezone=tz)
        status, res = request("PATCH", f"{HELIX}/schedule/settings?" + urllib.parse.urlencode(q),
                              headers=headers)
    else:
        sys.exit(f"Unknown action {action!r}")

    if status not in (200, 204):
        sys.exit(f"Twitch said no: {status} {res.get('message', '')}")
    print(f"Done: {action}")
    mark_changed()
    segments = (res.get("data") or {}).get("segments") if isinstance(res.get("data"), dict) else None
    if segments:
        show(segments, tz)


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else ""
    if what == "login-start":
        login_start()
    elif what == "login-finish":
        login_finish(*sys.argv[2:5])
    elif what == "run":
        run(json.loads(sys.argv[2] if len(sys.argv) > 2 and sys.argv[2].strip() else "{}"))
    else:
        sys.exit(__doc__)
