"""Monthly clean driving prizes: the draw on the staff page (GreMi, 30 Nov 2026).

The standings come from the site (league/prizes.json, race-stats scripts/prizes.py).
GreMi presses Draw live on stream, three times: prize 1 (Highest SR) is a draw
among the top 5 by SR, weighted (SR - 50)^2; prize 2 (Cleanest month) a draw
among the top 5 by penalty points per race without the prize 1 winner, weighted
1 / (points + 0.5)^2; then a random lottery ticket, drawn again when it belongs to
the winner of prize 1 or 2 (weighted top-5 draws: GreMi, 30 Nov 2026). Publish saves the result in race-stats
races/prizes.json, which locks the month (the site shows the saved result from
then on, whatever changes later), and posts the winners in #announcements.
The payout list ticks off each prize once it is paid. Owner only; staff can look.
"""
import datetime
import json
import secrets
import urllib.parse
import urllib.request

PATH = "races/prizes.json"
SITE = "https://gremigaming.github.io/race-stats/"
ANNOUNCEMENTS = 1079923632744173630   # 📢┃announcements
NOTIFY_ME = 1117766461147070554        # the only role announcements ping
UA = "DiscordBot (https://github.com/gremigaming/race-control-stats, 1.0)"
PRIZES = [("sr", "Highest SR"), ("clean", "Cleanest month"), ("lottery", "Clean race lottery")]

STYLE = """<style>
.pz-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:16px}
.pz-check{display:flex;gap:10px;align-items:flex-start;margin:8px 0}.pz-check .ok{color:#4ade80}.pz-check .no{color:#f87171}
.pz-row{display:flex;justify-content:space-between;gap:10px;margin:8px 0}
.pz-big{font-family:var(--mono);font-size:44px;font-weight:600;color:#3f3f46;text-align:center;margin:18px 0 10px}
.pz-draw{background:#22d3ee;color:#082f35;box-shadow:none;font-size:16px;font-weight:700;padding:14px 28px;min-height:48px}
.pz-draw[disabled]{background:#3f3f46;color:#a1a1aa;cursor:not-allowed}
.pz-pub{background:#fbbf24;color:#1c1917;box-shadow:none;font-weight:700;padding:12px 20px}
.pz-ghost{background:transparent;color:#d4d4d8;box-shadow:inset 0 0 0 1px #3f3f46}
.pz-ticket{display:flex;gap:10px;align-items:center;border-radius:8px;padding:10px 12px;margin:6px 0;background:#0f0f12;color:#a1a1aa}
.pz-ticket.win{background:rgba(34,211,238,.10);box-shadow:inset 0 0 0 1px #155e75;color:#fafafa}
.pz-ticket .t{font-family:var(--mono);width:52px}.pz-ticket.win .t{color:#22d3ee;font-weight:600}
.pz-pill{font-size:13px;font-weight:600;padding:6px 14px;border-radius:999px}
.sr{color:#c084fc}.cl{color:#4ade80}.lo{color:#22d3ee}
</style>"""


def pick(pool):
    """(winner, roll, total): a weighted random driver; weights in 1/10000 units so a roll can be checked."""
    ws = [max(1, round(x["weight"] * 10000)) for x in pool]
    roll = secrets.randbelow(sum(ws))
    n = roll
    for x, w in zip(pool, ws):
        if n < w:
            return x, roll, sum(ws)
        n -= w
    return pool[-1], roll, sum(ws)


def with_chance(pool):
    total = sum(x["weight"] for x in pool) or 1
    return [dict(x, chance=round(100 * x["weight"] / total, 1)) for x in pool]


def clean_pool(clean_draw, sr_winner, top=5):
    """Prize 2: the top 5 without the prize 1 winner (the 6th moves up)."""
    return with_chance([x for x in clean_draw if not sr_winner or x["name"] != sr_winner["name"]][:top])


def next_step(p):
    """What the next Draw press draws: "sr", "clean", "lottery" or None (all done)."""
    if not p:
        return "sr"
    return next((k for k in ("sr", "clean", "lottery") if k not in p), None)


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def month_of(h, key=None):
    """(the site's prize data, the month shown): by default the newest month that has ended."""
    data = h["site_json"]("league/prizes.json", ttl=30) or {}
    months = data.get("months") or []
    m = next((x for x in months if x["key"] == key), None) if key else None
    if m is None:
        m = next((x for x in months if x["status"] != "live"), None) or (months[0] if months else None)
    return data, m


def state(h, key):
    cfg, _ = h["gh_file"](PATH)
    return (cfg or {}).get("months", {}).get(key, {})


def checks(h, m, cfg_month):
    """[(ok, text, detail)] before a draw."""
    out = []
    end = m["end"]
    out.append((m["status"] != "live", "Month is over", f"ends {fmt_time(end)}" if m["status"] == "live" else
                (f"last race {race_label(m['lastRace'])}" if m.get("lastRace") else "")))
    being, unjudged = m["checks"].get("beingJudged", []), m["checks"].get("unjudged", [])
    # Races without a recording can't be judged; their incidents are dropped on purpose (GreMi, 30 Nov 2026),
    # so they're only mentioned here and don't block the draw (GreMi, 1 Dec 2026).
    no_rec = m["checks"].get("noRecording", [])
    note = f"; {len(no_rec)} without a recording, incidents dropped: {', '.join(race_label(f) for f in no_rec)}" if no_rec else ""
    out.append((not being and not unjudged, f"Every {m['label'].split()[0]} race judged",
                ("no open incidents" + note) if not being and not unjudged else
                "; ".join([f"{race_label(f)} still being judged" for f in being]
                          + [f"{race_label(f)} has no recording" for f in unjudged])))
    n = h["open_protests"]()
    out.append((n == 0, "No open protests", "" if n == 0 else f"{n} open: answer them first"))
    gen = (h["site_json"]("league/prizes.json", ttl=30) or {}).get("generated", "")
    fresh = bool(gen) and gen >= end
    out.append((fresh, "Site data is up to date", f"built {ago(gen)}" if gen else "no prize data yet"))
    return out


def race_label(file):
    if not file:
        return ""
    base = file.replace("Race_2_", "Race_").removeprefix("Race_").removesuffix(".json")
    parts = base.split("_")
    track = " ".join(parts[:-6])
    y, mo, d, hh, mm = parts[-6:-1]
    return f"{track} {int(d)} {datetime.date(int(y), int(mo), 1):%b} {hh}:{mm}"


def fmt_time(iso):
    try:
        t = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return t.astimezone(datetime.timezone(datetime.timedelta(hours=1))).strftime("%d %b %H:%M")
    except ValueError:
        return iso


def ago(iso):
    try:
        t = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return iso
    s = (datetime.datetime.now(datetime.timezone.utc) - t).total_seconds()
    return f"{int(s // 60)} min ago" if s < 7200 else f"{int(s // 3600)} h ago"


def page_body(user, q, h):
    e = h["e"]
    owner = h["is_owner"](int(user["id"]))
    data, m = month_of(h, (q.get("month") or [""])[0])
    if not m:
        return h["page"]("Prizes", "<h1>Prizes</h1><p class=muted>No prize data on the site yet.</p>", user, "prizes")
    st = state(h, m["key"])
    pending, result = st.get("pending"), st.get("result")
    cks = checks(h, m, st)
    ok_all = all(c[0] for c in cks)
    status = (("Locked and published", "background:#27272a;color:#e4e4e7") if result else
              ("Drawn, not published", "background:rgba(251,191,36,.12);color:#fde68a") if pending else
              ("Month still running", "background:#27272a;color:#a1a1aa") if m["status"] == "live" else
              ("Ready to draw", "background:rgba(74,222,128,.12);color:#86efac") if ok_all else
              ("Not ready: see the checks", "background:rgba(248,113,113,.12);color:#fca5a5"))
    months = [x for x in data.get("months", [])][:4]
    on = " style='box-shadow:inset 0 0 0 1px rgba(251,113,133,.5)'"
    tabs = " ".join(f"<a class=btn href='/prizes?month={x['key']}'{on if x['key'] == m['key'] else ''}>"
                    f"{e(x['label'])}{' (test)' if x.get('test') else ''}</a>" for x in months)
    csrf = h["csrf_token"](user)
    hidden = f"<input type=hidden name=csrf value='{e(csrf)}'><input type=hidden name=month value='{e(m['key'])}'>"
    body = [STYLE, f"<div class=pz-row style='align-items:flex-end;flex-wrap:wrap'><div><h1>{e(m['label'])} prize draw</h1>"
            f"<p class=muted>{'Owner only' if not owner else 'Only you can draw'} · do this live on stream"
            f"{' · <b>test month: no payout</b>' if m.get('test') else ''}</p></div>"
            f"<span class=pz-pill style='{status[1]}'>{status[0]}</span></div><p>{tabs}</p>"]

    # left: checks + prize 1 and 2
    only_recording = all(c[0] for i, c in enumerate(cks) if i != 1) and not m["checks"].get("beingJudged")
    left = ["<section class=card><h2 style='margin-top:0'>Before the draw</h2>"]
    for ok, text, detail in cks:
        left.append(f"<div class=pz-check><span class={'ok' if ok else 'no'}>{'✓' if ok else '✗'}</span>"
                    f"<span>{e(text)} <span class=muted>{'(' + e(detail) + ')' if detail else ''}</span></span></div>")
    r0 = result or pending or {}
    sr_pool = r0.get("srTop") if "srTop" in r0 else with_chance(m.get("srDraw") or [])
    sr_w = r0.get("sr")
    cl_pool = r0.get("cleanTop") if "clean" in r0 else clean_pool(r0.get("cleanDraw") or m.get("cleanDraw") or [], sr_w)
    cl_w = r0.get("clean")

    def pool_html(cls, title, pool, winner, value):
        out = [f"<div style='border-top:1px solid var(--line);margin-top:12px;padding-top:6px'><div class=pz-row>"
               f"<span class={cls}><b>{title}</b></span><span class=muted>top 5 draw</span></div>"]
        if not pool:
            out.append("<p class=muted>Nobody qualified.</p>")
        for x in pool:
            win = bool(winner) and x["name"] == winner["name"]
            out.append(f"<div class='pz-ticket{' win' if win else ''}'><span class=t>{x.get('chance', 0):.1f}%</span>"
                       f"<span style='flex:1;{'font-size:18px;font-weight:700' if win else ''}'>{e(x['name'])}</span>"
                       f"<span class=mono>{value(x)}</span>{'<span>winner</span>' if win else ''}</div>")
        return "".join(out) + "</div>"
    left.append(pool_html("sr", "Prize 1 · Highest SR", sr_pool, sr_w, lambda x: format(x["sr"], ".1f")))
    left.append(pool_html("cl", "Prize 2 · Cleanest month", cl_pool, cl_w, lambda x: format(x["perRace"], ".2f") + "/race"))
    left.append("<p class=muted>Chance within the top 5: (SR − 50)² for prize 1, 1 ÷ (points per race + 0.5)² for prize 2. "
                "The prize 1 winner is left out of prize 2 (the 6th moves up) and both winners' lottery tickets are drawn again.</p></section>")

    # right: the lottery
    pot = (result or pending or {}).get("pot") or m["lottery"]
    right = [f"<section class=card style='box-shadow:inset 0 0 0 1px #164e57'><div class=pz-row><h2 style='margin:0' class=lo>Clean race lottery</h2>"
             f"<span class=muted>{pot['total']} tickets · {len(pot['drivers'])} drivers</span></div>"]
    step = None if result else next_step(pending)
    if (result or pending) and not step:
        r = result or pending
        for d in r.get("draws", []):
            right.append(f"<div class='pz-ticket{'' if d.get('skipped') else ' win'}'><span class=t>#{d['ticket']}</span>"
                         f"<span style='flex:1;{'' if d.get('skipped') else 'font-size:18px;font-weight:700'}'>{e(d['name'])}</span>"
                         f"<span>{'already won · drawn again' if d.get('skipped') else ''}</span></div>")
        lo = r.get("lottery")
        if lo:
            nth = lo["ticket"] - lo["from"] + 1
            right.append(f"<p class=muted>Ticket #{lo['ticket']} = {e(lo['name'])}'s clean race number {nth} of the month"
                         f"{' (' + e(race_label(lo['file'])) + ')' if lo.get('file') else ''} · held {lo['tickets']} tickets (#{lo['from']}–{lo['to']}).</p>")
        elif not r.get("draws"):
            right.append("<p class=muted>Nobody in the pot.</p>")
        if pending and not result and owner:
            post_default = "" if m.get("test") else " checked"
            right.append(f"<form method=post action=/prizes-publish>{hidden}<input type=hidden name=back value='/prizes?month={e(m['key'])}'>"
                         f"<label class=muted style='display:block;margin:8px 0'><input type=checkbox name=post value=1{post_default}> "
                         f"Post the winners in #announcements (pings Notify Me)</label>"
                         f"<input type=text name=vod placeholder='VOD link of the draw (optional)' style='width:100%;margin-bottom:10px'>"
                         f"<button class=pz-pub>Publish results and lock {e(m['label'].split()[0])}</button></form>"
                         f"<form method=post action=/prizes-undo style='margin-top:8px'>{hidden}<input type=hidden name=back value='/prizes?month={e(m['key'])}'>"
                         f"<button class=pz-ghost>Undo draw</button></form>"
                         f"<p class=muted>Undo is only for mistakes (wrong month, data not ready). It stays in the log.</p>")
        if result:
            right.append(f"<p><b>{e(m['label'].split()[0])} is locked.</b> <span class=muted>Published {e(fmt_time(result['publishedAt']))}"
                         f"{' · posted in #announcements' if result.get('posted') else ''}.</span></p>"
                         f"<p><a class=btn href='{SITE}all/prizes?month={e(m['key'])}' target=_blank>Open results page</a></p>")
    else:
        can = owner and m["status"] != "live"
        label = {"sr": "Draw prize 1: Highest SR", "clean": "Draw prize 2: Cleanest month", "lottery": "Draw the lottery"}[step]
        last = (pending or {}).get("clean") if step == "lottery" else (pending or {}).get("sr")
        big = e(last["name"]) if last else "#???"
        right.append(f"<div class=pz-big{' style=color:#fafafa' if last else ''}>{big}</div>"
                     f"<form method=post action=/prizes-draw style='text-align:center'>{hidden}"
                     f"<input type=hidden name=back value='/prizes?month={e(m['key'])}'>")
        if pending:
            ok_all = True   # the checks ran before prize 1
        if not ok_all and only_recording:
            right.append("<label class=muted style='display:block;margin-bottom:10px'><input type=checkbox name=force value=1 "
                         "onchange=\"this.form.querySelector('button').disabled=!this.checked\"> Draw anyway: the races without a "
                         "recording were checked by hand</label>")
        hint = ("A weighted pick from the top 5 on the left." if step != "lottery" else
                f"A random ticket from 1 to {pot['total']}.")
        right.append(f"<button class=pz-draw{'' if can and ok_all else ' disabled'}>{label}</button>"
                     f"<p class=muted>{hint} Order: prize 1, prize 2, lottery. Every draw is logged.</p></form>")
        if pending and owner:
            right.append(f"<form method=post action=/prizes-undo style='margin-top:8px;text-align:center'>{hidden}"
                         f"<input type=hidden name=back value='/prizes?month={e(m['key'])}'><button class=pz-ghost>Undo draw</button></form>")
    right.append("</section>")
    body.append(f"<div class=pz-grid>{''.join(left)}{''.join(right)}</div>")

    # payouts
    if result:
        paid = st.get("paid", {})
        rows = []
        for k, title in PRIZES:
            w = result.get(k)
            if not w:
                continue
            p = paid.get(k)
            act = ""
            if owner and not m.get("test"):
                act = (f"<form method=post action=/prizes-paid class=inline>{hidden}<input type=hidden name=prize value={k}>"
                       f"<input type=hidden name=back value='/prizes?month={e(m['key'])}'>"
                       f"<button class={'pz-ghost' if p else ''}>{'Mark not paid' if p else 'Mark paid'}</button></form>")
            rows.append(f"<tr><td>{title}</td><td>{e(w['name'])}</td><td class=mono>{'test' if m.get('test') else '€' + str(data.get('rules', {}).get('amount', 10))}</td>"
                        f"<td>{'Paid ' + e(fmt_time(p['at'])) if p else '<span class=muted>not paid</span>'}</td><td>{act}</td></tr>")
        body.append("<section class=card><h2 style='margin-top:0'>Payouts</h2><table><tr><th>Prize</th><th>Driver</th><th>Amount</th>"
                    f"<th>Paid</th><th></th></tr>{''.join(rows)}</table></section>")
    log = st.get("log", [])
    if log:
        body.append("<details class=card><summary>Draw log</summary><table>"
                    + "".join(f"<tr><td class=mono>{e(fmt_time(x['at']))}</td><td>{e(x.get('by', ''))}</td><td>{e(x['what'])}</td></tr>"
                              for x in reversed(log)) + "</table></details>")
    return h["page"]("Prizes", "".join(body), user, "prizes")


def _owner(h, user):
    if not h["is_owner"](int(user["id"])):
        raise ValueError("only the owner can do this")


def _month_entry(cfg, key):
    cfg.setdefault("months", {})
    return cfg["months"].setdefault(key, {})


def draw_post(form, user, h):
    """One press = one prize, in order: prize 1, prize 2, lottery. The pools are frozen at the first press."""
    _owner(h, user)
    data, m = month_of(h, form.get("month"))
    if not m or m["key"] != form.get("month"):
        raise ValueError("unknown month")
    if m["status"] == "live":
        raise ValueError("the month isn't over yet")
    st = state(h, m["key"])
    if st.get("result"):
        raise ValueError("this month is published and locked")
    pending = st.get("pending")
    step = next_step(pending)
    if not step:
        raise ValueError("every prize is drawn: publish or undo")
    if step == "sr":
        cks = checks(h, m, {})
        bad = [c for i, c in enumerate(cks) if not c[0] and not (i == 1 and form.get("force") and not m["checks"].get("beingJudged"))]
        if bad:
            raise ValueError(f"{bad[0][1]}: {bad[0][2]}")
        pot = m["lottery"]
        pending = {"drawnAt": now_iso(), "by": user["name"], "draws": [],
                   "srTop": with_chance(m.get("srDraw") or []), "cleanDraw": m.get("cleanDraw") or [],
                   "pot": {"total": pot["total"], "drivers": [dict(d) for d in pot["drivers"]]}}
    p = dict(pending)
    if step == "sr":
        w = None
        if p["srTop"]:
            x, roll, tot = pick(p["srTop"])
            w = {k: x[k] for k in ("name", "sr", "races", "chance")} | {"roll": roll, "of": tot}
        p["sr"] = w
        what = f"Prize 1: {w['name']} ({w['chance']}% chance)" if w else "Prize 1: nobody qualified"
        msg = f"Prize 1: {w['name']}!" if w else "Prize 1: nobody qualified."
    elif step == "clean":
        pool = clean_pool(p.get("cleanDraw") or [], p.get("sr"))
        w = None
        if pool:
            x, roll, tot = pick(pool)
            w = {k: x[k] for k in ("name", "perRace", "points", "races", "chance")} | {"roll": roll, "of": tot}
        p["clean"], p["cleanTop"] = w, pool
        what = f"Prize 2: {w['name']} ({w['chance']}% chance)" if w else "Prize 2: nobody qualified"
        msg = f"Prize 2: {w['name']}!" if w else "Prize 2: nobody qualified."
    else:
        pot = p["pot"]
        won = {x["name"] for x in (p.get("sr"), p.get("clean")) if x}
        draws, lottery = [], None
        if pot["total"] and any(d["name"] not in won for d in pot["drivers"]):
            for _ in range(200):
                t = secrets.randbelow(pot["total"]) + 1
                d = next(x for x in pot["drivers"] if x["from"] <= t <= x["to"])
                if d["name"] in won:
                    draws.append({"ticket": t, "name": d["name"], "skipped": True, "why": "already won"})
                    continue
                draws.append({"ticket": t, "name": d["name"]})
                files = d.get("files") or []
                lottery = {"name": d["name"], "ticket": t, "total": pot["total"], "tickets": d["tickets"], "from": d["from"],
                           "to": d["to"], **({"file": files[t - d["from"]]} if len(files) > t - d["from"] else {})}
                break
        p["lottery"], p["draws"], p["drawnAt"] = lottery, draws, now_iso()
        p["pot"] = {"total": pot["total"], "drivers": [{k: v for k, v in d.items() if k != "files"} for d in pot["drivers"]]}
        p.pop("cleanDraw", None)
        what = "Lottery: " + (" then ".join(f"#{d['ticket']} {d['name']}{' (already won, drawn again)' if d.get('skipped') else ''}"
                                            for d in draws) or "no tickets")
        msg = f"Lottery: ticket #{lottery['ticket']}, {lottery['name']}!" if lottery else "Lottery: nobody in the pot."

    def edit(cfg):
        s = _month_entry(cfg, m["key"])
        if s.get("result"):
            raise ValueError("this month is published and locked")
        if next_step(s.get("pending")) != step:
            raise ValueError("someone else drew at the same time: reload the page")
        s["pending"] = p
        s.setdefault("log", []).append({"at": now_iso(), "by": user["name"], "what": what})
    h["save_json"](PATH, edit, f"Prizes: {m['label']} {dict(PRIZES)[step]} drawn", {"months": {}})
    return msg


def undo_post(form, user, h):
    _owner(h, user)
    key = form.get("month", "")

    def edit(cfg):
        s = _month_entry(cfg, key)
        if s.get("result"):
            raise ValueError("this month is published and locked")
        if not s.get("pending"):
            raise ValueError("nothing to undo")
        p = s.pop("pending")
        s.setdefault("undone", []).append(p)
        s.setdefault("log", []).append({"at": now_iso(), "by": user["name"], "what": "Draw undone"})
    h["save_json"](PATH, edit, f"Prizes: {key} draw undone", {"months": {}})
    return "Draw undone. It stays in the log."


def publish_post(form, user, h):
    _owner(h, user)
    key = form.get("month", "")
    vod = (form.get("vod") or "").strip()
    if vod and not vod.startswith("https://"):
        raise ValueError("the VOD link must start with https://")
    _, m = month_of(h, key)
    out = {}

    def edit(cfg):
        s = _month_entry(cfg, key)
        if s.get("result"):
            raise ValueError("already published")
        if not s.get("pending") or next_step(s["pending"]):
            raise ValueError("draw all three prizes first")
        r = dict(s["pending"], publishedAt=now_iso(), publishedBy=user["name"], **({"vod": vod} if vod else {}))
        s["result"] = r
        s.pop("pending")
        s.setdefault("log", []).append({"at": r["publishedAt"], "by": user["name"], "what": "Published and locked"})
        out["r"] = r
    h["save_json"](PATH, edit, f"Prizes: {m['label'] if m else key} results published", {"months": {}})
    msg = f"Published. {m['label'].split()[0] if m else key} is locked; the site shows the winners in a few minutes."
    if form.get("post"):
        try:
            mid = post_results(m, out["r"], h)

            def mark(cfg):
                _month_entry(cfg, key)["result"]["posted"] = mid
            h["save_json"](PATH, mark, f"Prizes: {key} results posted on Discord", {"months": {}})
            msg += " The winners are posted in #announcements."
        except Exception as ex:
            msg += f" The Discord post failed: {h['explain'](ex)}"
    return msg


def paid_post(form, user, h):
    _owner(h, user)
    key, prize = form.get("month", ""), form.get("prize", "")
    if prize not in dict(PRIZES):
        raise ValueError("unknown prize")

    def edit(cfg):
        s = _month_entry(cfg, key)
        if not s.get("result"):
            raise ValueError("publish first")
        paid = s.setdefault("paid", {})
        if paid.get(prize):
            paid.pop(prize)
            what = f"{dict(PRIZES)[prize]} marked not paid"
        else:
            paid[prize] = {"at": now_iso(), "by": user["name"]}
            what = f"{dict(PRIZES)[prize]} marked paid"
        s.setdefault("log", []).append({"at": now_iso(), "by": user["name"], "what": what})
    h["save_json"](PATH, edit, f"Prizes: {key} payout list", {"months": {}})
    return "Saved."


def results_text(m, r, linked):
    """The #announcements post. linked: driver name -> Discord user id (linked members get a mention)."""
    def who(name):
        uid = linked.get(name.lower())
        return f"**{name}** (<@{uid}>)" if uid else f"**{name}**"
    month = m["label"].split()[0]
    lines = [f"🏆 **{m['label']} clean driving prizes: the winners!** <@&{NOTIFY_ME}>", ""]
    if r.get("sr"):
        lines.append(f"🟣 **Highest SR draw:** {who(r['sr']['name'])} with **{r['sr']['sr']:.1f} SR** ({r['sr']['races']} races"
                     f"{', ' + format(r['sr']['chance'], '.0f') + '% chance' if r['sr'].get('chance') is not None else ''})")
    if r.get("clean"):
        lines.append(f"🟢 **Cleanest month draw:** {who(r['clean']['name'])} with **{r['clean']['perRace']:.2f} penalty points per race** "
                     f"({r['clean']['races']} races{', ' + format(r['clean']['chance'], '.0f') + '% chance' if r['clean'].get('chance') is not None else ''})")
    if r.get("lottery"):
        lo = r["lottery"]
        lines.append(f"🎟️ **Clean race lottery:** {who(lo['name'])}, ticket **#{lo['ticket']}** of {lo['total']} "
                     f"({lo['tickets']} clean races)")
    lines.append("")
    if m.get("test"):
        lines.append(f"🧪 {month} was our test month, so there's no prize money this time. The real prizes start now!")
    else:
        lines.append("Congrats! We'll contact the winners on Discord for their €10 prize. 💚")
    lines.append(f"Every standing and every lottery ticket: <{SITE}all/prizes?month={m['key']}>")
    lines.append("-# A new month means a fresh start: 10 races gets you in for all three prizes.")
    return "\n".join(lines)


def post_results(m, r, h):
    try:
        from bot import links as L
        linked = {v["driver"].lower(): int(uid) for uid, v in L.Links().read().items()}
    except Exception:
        linked = {}
    names = [x["name"].lower() for x in (r.get("sr"), r.get("clean"), r.get("lottery")) if x]
    users = [str(linked[n]) for n in names if n in linked]
    body = {"content": results_text(m, r, linked), "allowed_mentions": {"roles": [str(NOTIFY_ME)], "users": users}}
    req = urllib.request.Request(f"https://discord.com/api/v10/channels/{ANNOUNCEMENTS}/messages",
                                 data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bot {h['bot_token']}", "Content-Type": "application/json",
                                          "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read())["id"]
