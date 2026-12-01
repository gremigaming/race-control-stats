"""Staff grading of the AI steward's least-sure calls (GreMi, 1 Dec 2026).

After every stream Claude picks the 5 steward calls it is least sure about and writes them in GreMi's
per-touch grading format to race-stats grading/steward/<date>.json (scripts/ai_steward/staff_page.py).
Staff open /steward (Discord login), answer Agree / Disagree / Not sure per incident and, on Disagree,
tick the at-fault driver(s) per touch with their own type, severity and note. Answers are kept per staff
member on this server (ANSWERS_FILE); staff never see each other's. Race Control posts the page in
MOD-CHAT once GreMi approved it and, 24 h later, every answer for Claude's review (bot/steward_grading.py).
Nothing here changes a call: Claude reviews the answers and asks GreMi first.
"""
import contextlib
import fcntl
import json
import os
import pathlib
import re
import time

RAW = "https://raw.githubusercontent.com/gremigaming/race-stats/main/grading/steward/"
ANSWERS_FILE = pathlib.Path(os.environ.get("STEWARD_ANSWERS_FILE", "/var/lib/race-control/steward_answers.json"))
TEMPLATE = pathlib.Path(__file__).with_name("steward_page.html")
STREAM = re.compile(r"^\d{4}-\d\d-\d\d[a-z]?$")
ID = re.compile(r"^[0-9A-Za-z-]{3,40}$")
_cache = {}


def fetch(name, ttl=300):
    """A file of race-stats grading/steward/ (index.json, <date>.json), cached for ttl seconds."""
    now = time.time()
    hit = _cache.get(name)
    if hit and now - hit[0] < ttl:
        return hit[1]
    from staff.app import http
    try:
        data = http(RAW + name + f"?t={int(now)}")
    except Exception:
        data = hit[1] if hit else None
    _cache[name] = (now, data)
    return data


def streams():
    return fetch("index.json") or []


def batch(stream):
    if not STREAM.match(stream or ""):
        return None
    return fetch(f"{stream}.json")


def read_answers():
    try:
        return json.loads(ANSWERS_FILE.read_text())
    except (FileNotFoundError, ValueError):
        return {}


@contextlib.contextmanager
def _locked():
    ANSWERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(str(ANSWERS_FILE) + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = read_answers()
        yield data
        tmp = ANSWERS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False))
        tmp.replace(ANSWERS_FILE)


def _key(name):
    name = re.sub(r"^#\d+\s+", "", name or "")
    return re.sub(r"[^a-z0-9]", "", name.lower()).removeprefix("ttv")


def visible_items(b, uid):
    """The batch's incidents minus the ones this staff member drove in (their /link)."""
    from staff import grading
    me = grading.linked_driver(uid)
    mine = _key(me) if me else None
    return [i for i in b.get("items") or [] if not mine or mine not in {_key(d) for d in i.get("drivers") or []}]


def page(user, q, csrf, esc):
    """The grading page for one stream (?s=<date>, default the newest)."""
    uid = int(user["id"])
    s = (q.get("s") or [""])[0]
    if not s:
        idx = streams()
        s = idx[0]["stream"] if idx else ""
    b = batch(s)
    if not b:
        return None
    mine = read_answers().get(b["stream"], {}).get(str(uid), {}).get("answers", {})
    cfg = {"stream": b["stream"], "csrf": csrf, "races": b.get("races") or [], "items": visible_items(b, uid), "answers": mine}
    html = TEMPLATE.read_text(encoding="utf-8")
    html = html.replace("__CFG__", json.dumps(cfg, ensure_ascii=False).replace("<", "\\u003c"))
    return html.replace("__TITLE__", esc(b.get("title") or "Staff grading")).replace("__NAME__", esc(user.get("name") or ""))


def save(user, payload):
    """One staff member's answer on one incident. Returns a message, raises ValueError on bad input."""
    b = batch(str(payload.get("stream") or ""))
    iid = str(payload.get("id") or "")
    if not b or not ID.match(iid) or iid not in {i["id"] for i in b.get("items") or []}:
        raise ValueError("unknown incident")
    if iid not in {i["id"] for i in visible_items(b, int(user["id"]))}:
        raise ValueError("you drove in this incident")
    ans = payload.get("answer")
    if not isinstance(ans, dict):
        raise ValueError("no answer")
    raw = json.dumps(ans, ensure_ascii=False)
    if len(raw) > 20000:
        raise ValueError("answer too long")
    ans = json.loads(raw)
    ans["saved"] = int(time.time())
    with _locked() as data:
        row = data.setdefault(b["stream"], {}).setdefault(str(user["id"]), {"name": user.get("name") or ""})
        row["name"] = user.get("name") or row.get("name", "")
        row.setdefault("answers", {})[iid] = ans
    return "Saved"
