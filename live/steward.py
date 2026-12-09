"""Live AI steward (GreMi 30 Nov 2026): every race is judged while it is driven, and no incident goes on
the website before its call is in (no calls changing while he shows them on stream).

    1. Lights out (a race session sends its first frames): the server starts the steward routine
       (a Claude Code routine with an API trigger: STEWARD_FIRE_URL + STEWARD_FIRE_TOKEN) with the uid.
    2. The routine reads the race while it runs, all with "Authorization: Bearer STEWARD_TOKEN":
         GET  /steward/sessions                     races of the last hours (uid, track, bytes, finished)
         GET  /steward/rec/<uid>?from=<byte>        the race recording from that byte (gzip, readable while
                                                    it grows: the recorder sync-flushes every 2 s)
         GET  /steward/calls/<uid>                  what it sent so far (to pick up after a restart)
         GET  /steward/send?d=<base64url(zlib(JSON))> {"uid", "calls": {id: call}, "candidates": [ids],
                                                     "checked_until": t, "done": bool} -> {"ok": ...}
                                                    (GET only: the websockets server takes no POST)
    3. The fail-safe (check()): a finished race counts as judged only when the routine said done, its scan
       reached the end of the race, every candidate it found has a call and every contact the game
       logged is inside a judged incident. Until then the race stays "being judged" on the site (the
       league build reads DATA_DIR/steward through STEWARD_DIR) and, after STEWARD_ALERT_AFTER, staff
       get a Discord alert (STEWARD_ALERT_WEBHOOK) to judge it by hand. There is no engine fallback.

Off unless STEWARD_LIVE=1 (STEWARD_HOLD=0 = trial: judge, but show nothing different yet). Calls are stored in DATA_DIR/steward/<uid>.json.
"""
import base64
import hmac
import glob
import json
import os
import threading
import time
import urllib.request
import zlib

ON = os.environ.get("STEWARD_LIVE", "") == "1"
# STEWARD_HOLD=0: a trial (shadow) run: the routine judges, but the replay keeps the engine's calls
# (the league site holds races only from scripts/ai_steward live-from.txt / STEWARD_LIVE_FROM)
HOLD = ON and os.environ.get("STEWARD_HOLD", "1") == "1"
TOKEN = os.environ.get("STEWARD_TOKEN", "")
FIRE_URL = os.environ.get("STEWARD_FIRE_URL", "")
FIRE_TOKEN = os.environ.get("STEWARD_FIRE_TOKEN", "")
FIRE_BETA = os.environ.get("STEWARD_FIRE_BETA", "experimental-cc-routine-2026-04-01")
ALERT_HOOK = os.environ.get("STEWARD_ALERT_WEBHOOK", "")
ALERT_AFTER = float(os.environ.get("STEWARD_ALERT_AFTER", "300"))   # s after the flag
LIST_HOURS = 6
MAX_READ = 16 << 20
COLL_SLACK = 2.0      # s: a game contact counts as judged inside [t0 - slack, t1 + slack] of a judged call

_lock = threading.Lock()


def folder(data_dir):
    d = os.path.join(data_dir, "steward")
    os.makedirs(d, exist_ok=True)
    return d


def authorized(headers):
    auth = headers.get("Authorization", "")
    return bool(TOKEN) and hmac.compare_digest(auth, f"Bearer {TOKEN}")


def load(data_dir, uid):
    try:
        with open(os.path.join(folder(data_dir), f"{uid}.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"uid": uid, "calls": {}, "candidates": [], "checked_until": 0, "done": False, "updates": 0}


def save(data_dir, uid, data):
    p = os.path.join(folder(data_dir), f"{uid}.json")
    with open(p + ".tmp", "w") as f:
        json.dump(data, f, separators=(",", ":"))
    os.replace(p + ".tmp", p)


def unpack(d):
    return zlib.decompress(base64.urlsafe_b64decode(d + "=" * (-len(d) % 4))).decode("utf-8")


def receive(data_dir, msg, sessions_by_hex):
    """One message from the routine: merge its calls into the race's steward file."""
    try:
        m = json.loads(msg)
    except ValueError:
        return {"ok": False, "error": "not JSON"}
    uid = m.get("uid")
    if not isinstance(uid, str) or sessions_by_hex(uid) is None and not os.path.exists(os.path.join(folder(data_dir), f"{uid}.json")):
        return {"ok": False, "error": "unknown race uid"}
    calls = m.get("calls") or {}
    if not isinstance(calls, dict):
        return {"ok": False, "error": "calls must be {id: call}"}
    with _lock:
        d = load(data_dir, uid)
        now = time.time()
        for k, v in calls.items():
            if isinstance(v, dict):
                d["calls"][str(k)] = v
                d.setdefault("call_at", {}).setdefault(str(k), now)   # when each call came in (timing audits)
        if isinstance(m.get("candidates"), list):
            d["candidates"] = sorted(set(d["candidates"]) | {str(x) for x in m["candidates"]})
            seen = d.setdefault("found_at", {})
            for c in d["candidates"]:
                seen.setdefault(c, now)
        if isinstance(m.get("checked_until"), (int, float)):
            d["checked_until"] = max(d.get("checked_until") or 0, float(m["checked_until"]))
        if "done" in m:
            d["done"] = bool(m["done"])
        for k in ("routine", "note"):
            if isinstance(m.get(k), str):
                d[k] = m[k][:500]
        sess = sessions_by_hex(uid)
        if sess is not None:   # what the league build needs to match the race file (scripts/ai_steward/live_calls.py)
            mf = sess.manifest()
            d.update(track=mf["track"], started=mf["started"], laps=mf["laps"],
                     coll=[{"t": e["t"], "a": e["a"], "b": e["b"]} for e in sess.meta.get("events") or [] if e.get("code") == "COLL" and "a" in e])
        d["updates"] = d.get("updates", 0) + 1
        d["updated"] = time.time()
        save(data_dir, uid, d)
    return {"ok": True, "calls": len(d["calls"]), "missing": check(data_dir, sessions_by_hex(uid))["missing"] if sessions_by_hex(uid) else None}


def race_end(s):
    """Session time when the race was over: the last frame (the recording stops after the classification)."""
    return s.newest() or 0.0


def check(data_dir, s):
    """The fail-safe: is every part of this race judged? {"judged": bool, "missing": [what is left]}"""
    uid = s.meta["uid"]
    d = load(data_dir, uid)
    missing = []
    if not d.get("done"):
        missing.append("the steward has not said it is done")
    end = race_end(s)
    if s.meta.get("finished") and end and (d.get("checked_until") or 0) < end - 5:
        missing.append(f"scanned until {d.get('checked_until') or 0:.0f} s of {end:.0f} s")
    calls = d.get("calls") or {}
    nocall = [c for c in d.get("candidates") or [] if c not in calls]
    if nocall:
        missing.append(f"{len(nocall)} found but not judged: " + ", ".join(nocall[:5]))
    spans = []
    for c in calls.values():
        try:
            spans.append((float(c["t0"]) - COLL_SLACK, float(c.get("t1", c["t0"])) + COLL_SLACK, {int(x) for x in c.get("car_ids") or []}))
        except (KeyError, TypeError, ValueError):
            pass
    for e in s.meta.get("events") or []:
        if e.get("code") != "COLL" or "a" not in e or e.get("t", 0) < 5:
            continue
        if not any(a <= e["t"] <= b and {e["a"], e["b"]} <= cars for a, b, cars in spans):
            missing.append(f"game contact at {e['t']:.1f} s (cars {e['a']} and {e['b']}) is in no judged incident")
            if len(missing) > 12:
                break
    return {"uid": uid, "judged": not missing, "missing": missing, "calls": len(calls)}


def fire(s, note):
    """Start the steward routine for this race (once per race, kept in the steward file)."""
    uid = s.meta["uid"]
    if not (FIRE_URL and FIRE_TOKEN):
        note("steward: STEWARD_FIRE_URL / STEWARD_FIRE_TOKEN not set, the routine can't be started")
        return False
    m = s.manifest()
    text = json.dumps({"race_uid": uid, "track": m["track"], "laps": m["laps"], "started": m["started"],
                       "server": "https://live.gremigaming.com",
                       "steward_token": TOKEN})   # the routine uses it to read the race and send calls
    req = urllib.request.Request(FIRE_URL, data=json.dumps({"text": text}).encode(), method="POST", headers={
        "Authorization": f"Bearer {FIRE_TOKEN}", "Content-Type": "application/json",
        "anthropic-version": "2023-06-01", "anthropic-beta": FIRE_BETA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read(2000).decode("utf-8", "replace")
        return body or True
    except Exception as ex:
        note(f"steward: starting the routine for {uid} failed: {ex}")
        return False


def alert(text, note):
    if not ALERT_HOOK:
        note(f"steward alert (no STEWARD_ALERT_WEBHOOK): {text}")
        return
    try:
        req = urllib.request.Request(ALERT_HOOK, data=json.dumps({"content": text[:1900], "allowed_mentions": {"parse": []}}).encode(),
                                     method="POST", headers={"Content-Type": "application/json", "User-Agent": "race-live"})
        urllib.request.urlopen(req, timeout=20).read()
    except Exception as ex:
        note(f"steward alert failed: {ex}")


def tick(data_dir, sessions, note, notify_league):
    """Housekeeping (every 2 s, in a thread): start routines at lights out, run the fail-safe after the flag."""
    if not ON:
        return
    now = time.time()
    for s in list(sessions.values()):
        try:      # one broken race must never stop the others from being started or checked
            tick_one(data_dir, s, now, note, notify_league)
        except Exception as ex:
            key = f"{type(ex).__name__}: {ex}"
            if getattr(s, "_tick_error", None) != key:
                s._tick_error = key
                note(f"steward: race {s.meta.get('uid')} check failed: {key}")


def tick_one(data_dir, s, now, note, notify_league):
    if not s.is_race() or s.newest() is None:
        return
    uid = s.meta["uid"]
    st = s.meta.setdefault("steward", {})
    if not st.get("fired") and not s.meta["finished"] and s.newest() > 1:
        st["fired"] = now
        st["fire_reply"] = str(fire(s, note))[:300]
        s.dirty = True
        with _lock:     # kept in the steward file too, so a missed race can be traced after the fact
            d = load(data_dir, uid)
            m = s.manifest()
            d.update(fired_at=now, fire_reply=st["fire_reply"], track=d.get("track") or m.get("track"),
                     started=d.get("started") or m.get("started"), laps=d.get("laps") or m.get("laps"))
            save(data_dir, uid, d)
    if s.meta["finished"] and s.meta.get("published") and not st.get("judged"):
        c = check(data_dir, s)
        if c["judged"]:
            st["judged"] = now
            with _lock:
                d = load(data_dir, uid)
                d.update(judged=True, judged_at=now, finished_at=s.meta.get("finished_at"),
                         coll=[{"t": e["t"], "a": e["a"], "b": e["b"]} for e in s.meta.get("events") or [] if e.get("code") == "COLL" and "a" in e])
                save(data_dir, uid, d)
            def _publish():      # in its own thread: a slow upload must not hold up the next race's start
                notify_league(uid)     # first: the league build now shows the race's incidents
                try:
                    if HOLD:
                        republish(s, data_dir)   # the replay viewer gets the calls too
                except Exception as ex:
                    note(f"steward: replay calls for {uid} not published: {ex}")
            threading.Thread(target=_publish, daemon=True).start()
            s.dirty = True
        elif now - s.meta.get("finished_at", now) > ALERT_AFTER and not st.get("alerted"):
            st["alerted"] = now
            s.dirty = True
            m = s.manifest()
            alert(f"Race steward: {m['track']} ({m['started'][11:16]} UTC) is not fully judged "
                  f"{ALERT_AFTER / 60:.0f} min after the flag, so its incidents stay hidden on the site. "
                  f"Missing: {'; '.join(c['missing'][:6])}. Judge it by hand (scripts/ai_steward).", note)


def races_public(data_dir):
    """Every race the steward knows of, without calls: was it started, is it judged (for tracing misses)."""
    out = []
    for p in glob.glob(os.path.join(folder(data_dir), "*.json")):
        try:
            with open(p) as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        out.append({k: d.get(k) for k in ("uid", "track", "started", "fired_at", "done", "judged", "updates")}
                   | {"calls": len(d.get("calls") or {}), "routine_started": bool(d.get("fire_reply") and "session" in d["fire_reply"])})
    return sorted(out, key=lambda x: x.get("started") or "")


PROGRESS_HOURS = 3


def progress_public(data_dir, sessions):
    """Public, counts only (GreMi 2026-12-09): how far the steward is with each recent race, for the
    "Being judged: 64%" line on the site's incident viewer. Calls themselves stay private until judged."""
    now = time.time()
    out = []
    for s in list(sessions.values()):
        try:
            if not s.is_race() or s.newest() is None:
                continue
            if s.meta["finished"] and now - s.meta.get("finished_at", now) > PROGRESS_HOURS * 3600:
                continue
            uid = s.meta["uid"]
            d = load(data_dir, uid)
            cands = d.get("candidates") or []
            calls = d.get("calls") or {}
            done = sum(1 for c in cands if c in calls)
            end = race_end(s) or 0.0
            scan = min(1.0, (d.get("checked_until") or 0) / end) if end > 0 else 0.0
            judge = done / len(cands) if cands else (1.0 if scan >= 0.99 else 0.0)
            judged = bool(d.get("judged") or s.meta.get("steward", {}).get("judged"))
            pct = 100 if judged else min(99, int(100 * (0.2 * scan + 0.8 * judge)))
            out.append({"uid": uid, "track": s.manifest().get("track"), "started": s.manifest().get("started"),
                        "finished": bool(s.meta["finished"]), "judged": judged, "found": len(cands),
                        "judged_count": done, "scanned_s": round(d.get("checked_until") or 0, 1),
                        "race_s": round(end, 1), "pct": pct, "updated": d.get("updated")})
        except Exception:   # one odd race must not break the endpoint
            continue
    return {"on": ON, "now": now, "races": sorted(out, key=lambda r: r.get("started") or "", reverse=True)}


def judged_public(data_dir, uid=None):
    """Judged races are public (their calls are on the site anyway): the Pages build reads them here,
    so the site never depends on the routine pushing its copy to GitHub. Unjudged races stay private."""
    keep = ("uid", "track", "started", "laps", "calls", "candidates", "checked_until", "done", "judged",
            "judged_at", "coll")
    out = {}
    for p in glob.glob(os.path.join(folder(data_dir), "*.json")):
        u = os.path.basename(p)[:-5]
        if uid and u != uid:
            continue
        try:
            with open(p) as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        if d.get("judged"):
            out[u] = {k: d[k] for k in keep if k in d}
    return out


def sessions_list(data_dir, sessions):
    now = time.time()
    out = []
    for s in sessions.values():
        if not s.is_race():
            continue
        if s.meta["finished"] and now - s.meta.get("finished_at", now) > LIST_HOURS * 3600:
            continue
        m = s.manifest()
        size = os.path.getsize(s.rec_path) if os.path.exists(s.rec_path) else 0
        out.append({"uid": m["uid"], "track": m["track"], "laps": m["laps"], "started": m["started"],
                    "finished": m["finished"], "newest_t": s.newest(), "bytes": size,
                    "recording": os.path.basename(s.rec_path), "steward": s.meta.get("steward", {}),
                    "check": check(data_dir, s)})
    return sorted(out, key=lambda r: r["started"], reverse=True)


def read_rec(s, start):
    """Recording bytes from `start` (at most MAX_READ). Returns (bytes, total size)."""
    s.sync_recording()
    if not os.path.exists(s.rec_path):
        return b"", 0
    size = os.path.getsize(s.rec_path)
    with open(s.rec_path, "rb") as f:
        f.seek(max(0, min(start, size)))
        return f.read(MAX_READ), size


def bundle_verdicts(m, calls):
    """The steward's calls on the replay's incidents (live/final.py bundle): same keys as the engine's verdict.
    Until a race is judged its incidents say "Being judged" (hold())."""
    calls = [c for c in (calls or {}).values() if isinstance(c, dict) and "t0" in c]
    for inc in m.get("incidents") or []:
        cars = {d["car"] for d in inc.get("drivers") or []}
        best = None
        for c in calls:
            cc = {int(x) for x in c.get("car_ids") or []}
            if len(cc & cars) < min(2, len(cars)):
                continue
            t0, t1 = float(c["t0"]), float(c.get("t1", c["t0"]))
            if t0 - COLL_SLACK <= inc["t1"] and inc["t0"] <= t1 + COLL_SLACK:
                gap = abs(t0 - inc["t0"])
                if best is None or gap < best[0]:
                    best = (gap, c)
        if best is None:
            inc["verdict"] = {"verdict": "No further action", "rule": "AI", "why": ""}
            for d in inc.get("drivers") or []:
                d["verdict"] = "No further action"
            continue
        c = best[1]
        faults = [int(a["car"]) for a in c.get("at_fault") or [] if "car" in a] if c.get("call") in ("fault", "both") else []
        sev = max([int(a.get("sev") or 0) for a in c.get("at_fault") or []] or [int(c.get("sev") or 0)]) if faults else 0
        word = {"ri": "Racing incident", "none": "No further action"}.get(c.get("call"), "At fault")
        inc["verdict"] = {"verdict": word if not faults else "At fault", "at_fault": faults[0] if faults else None,
                          "rule": "AI", "severity": sev, "why": (c.get("why") or "")[:400]}
        for d in inc.get("drivers") or []:
            d["verdict"] = ("At fault" if d["car"] in faults else "Not at fault") if faults else word
    return m


def hold(m):
    for inc in m.get("incidents") or []:
        inc["verdict"] = {"verdict": "Being judged", "rule": "AI", "why": "The stewards are judging this race."}
        for d in inc.get("drivers") or []:
            d["verdict"] = "Being judged"
    return m


def republish(s, data_dir):
    from live import publish
    uid = s.meta["uid"]
    p = os.path.join(s.dir, "final", uid, "manifest.json")
    with open(p) as f:
        m = json.load(f)
    bundle_verdicts(m, load(data_dir, uid).get("calls"))
    with open(p + ".tmp", "w") as f:
        json.dump(m, f, separators=(",", ":"))
    os.replace(p + ".tmp", p)
    publish.put_json(publish.client(), f"{m['uid']}/manifest.json", m, 60)
