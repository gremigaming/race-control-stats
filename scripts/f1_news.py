"""Writes bot/racing.md, the real-F1 facts Race Control's quick answers use, from
the free Jolpica F1 API (the Ergast successor, no key). GreMi 2026-12-09: the
routine that kept racing.md up to date died on 22 Oct, so the bot thought
Singapore was the last race in December. Runs daily in .github/workflows/f1_news.yml.

Lines starting with "WEC:" or "LMU:" in the current file are kept as they are
(they are written by hand). The F1 part stays under the 600 characters the bot's
prompt budget allows for this file.
"""
import datetime
import json
import pathlib
import sys
import urllib.request

API = "https://api.jolpi.ca/ergast/f1/"
OUT = pathlib.Path(__file__).resolve().parent.parent / "bot" / "racing.md"
KEEP = ("WEC:", "LMU:")
LIMIT = 600


def get(path):
    req = urllib.request.Request(API + path, headers={"User-Agent": "race-control-f1-news"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)["MRData"]


def races(data):
    return data.get("RaceTable", {}).get("Races", [])


def day(race):
    d = datetime.date.fromisoformat(race["date"])
    return f"{d.day} {d.strftime('%b')}"


def name(race):
    return race["raceName"].replace(" Grand Prix", " GP")


def driver(result):
    return result["Driver"]["familyName"]


def podium(race):
    res = race.get("Results") or []
    top = [driver(r) for r in res[:3]]
    if not top:
        return ""
    text = f"{top[0]} won" + (f", {top[1]} 2nd" if len(top) > 1 else "") + (f", {top[2]} 3rd" if len(top) > 2 else "")
    pole = next((driver(r) for r in res if r.get("grid") == "1"), None)
    if pole and pole != top[0]:
        text += f" (pole {pole})"
    return text


def build(today):
    last = races(get("current/last/results.json?limit=40"))
    if not last:
        raise SystemExit("no last race in the API answer")
    last = last[0]
    season, rnd = last["season"], int(last["round"])
    lines = [f"Updated {today.isoformat()} (Jolpica F1 API). Today is {today.strftime('%A %d %b %Y')}.",
             f"F1 latest: {name(last)}, {day(last)} {season} (round {rnd}). {podium(last)}."]
    if rnd > 1:
        before = races(get(f"{season}/{rnd - 1}/results.json?limit=3"))
        if before:
            lines.append(f"Before: {name(before[0])}, {day(before[0])}. {podium(before[0])}.")
    table = get(f"{season}/driverStandings.json").get("StandingsTable", {}).get("StandingsLists", [])
    calendar = races(get(f"{season}.json?limit=40"))
    upcoming = [r for r in calendar if datetime.date.fromisoformat(r["date"]) >= today]
    if table:
        rows = table[0]["DriverStandings"][:4]
        standings = ", ".join(f"{r['Driver']['familyName']} {r['points']}" for r in rows)
        if not upcoming and rows:
            lines.append(f"{season} champion: {rows[0]['Driver']['givenName']} {rows[0]['Driver']['familyName']}. "
                         f"Final standings: {standings}.")
        else:
            lines.append(f"Standings after round {rnd} of {len(calendar)}: {standings}.")
    if upcoming:
        lines.append("F1 next: " + ", ".join(f"{name(r)} {day(r)}" for r in upcoming[:3]) + ".")
    else:
        try:
            nxt = races(get(f"{int(season) + 1}.json?limit=3"))
        except Exception:  # next year's calendar may not be in the API yet
            nxt = []
        lines.append(f"The {season} season is over." + (
            f" {int(season) + 1} starts with {name(nxt[0])} on {day(nxt[0])} {nxt[0]['date'][:4]}." if nxt else ""))
    text = "\n".join(lines)
    while len(text) > LIMIT and len(lines) > 2:  # drop the least important line
        lines.pop(2 if len(lines) > 3 else -1)
        text = "\n".join(lines)
    return text


def main():
    today = datetime.date.today()
    try:
        f1 = build(today)
    except Exception as e:  # keep the old file rather than write a broken one
        print(f"F1 news not updated: {e}", file=sys.stderr)
        return 1
    old = OUT.read_text(encoding="utf-8").splitlines() if OUT.exists() else []
    kept = [line for line in old if line.startswith(KEEP)]
    OUT.write_text(f1 + ("\n" + "\n".join(kept) if kept else "") + "\n", encoding="utf-8")
    print(OUT.read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
