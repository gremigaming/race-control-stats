"""Decides which Discord events Race Control hands to Claude. No Discord or
network code here, so it can be tested on its own.

Flow: the owner or a moderator on the allow-list tags Race Control. The bot
wakes Claude and shows typing until Claude replies. Claude answers questions directly; for
a server change it posts a plan starting with PLAN_MARK, and only carries it out
after the owner reacts to that plan with APPROVE.
"""
import json
import pathlib
import re
import unicodedata
from zoneinfo import ZoneInfo

STAFF_FILE = pathlib.Path(__file__).with_name("staff.json")
PLAN_MARK = "\U0001F4CB Plan"
REQUEST_MARK = "\U0001F4CB Change request"
CHANGE_REQUESTS_ID = 1557354121743306772  # staff only, where requests wait for GreMi's ✅
# The quick model's hand-off words. It sometimes writes "Got it! CHANGE: ...",
# so they count anywhere in the reply, not only at the start.
MARKER = re.compile(r"\b(CHANGE|RESEARCH)\s*:\s*")
# Staff asking outright for a change request, a routine or a code change: this
# always becomes a change request, whatever the quick model says.
ASKS_CHANGE = re.compile(
    r"change[- ]?request|wijzigingsverzoek|\brun (a|the|your) routine"
    r"|\b(edit|change|update|aanpassen|wijzig)\w*\b.{0,25}\b(your|je|jouw) (own )?code", re.I)
# Bot files whose change needs a restart (briefing.md and racing.md are read live)
RESTART_FILES = re.compile(r"^(bot/(.+\.py|requirements\.txt|twitch_(chat|owner)\.sealed|youtube\.sealed|twitch_timers\.json|giveaway\.json|checkin\.json|welcome\.json|scheduled_posts\.json|challenges\.json|giveaway_overlay\.html|socials_overlay\.html)|staff/.+\.py|giveaway/.+)$")  # staff: the bot pulls, the staff page reloads itself
TZ = ZoneInfo("Europe/Amsterdam")
APPROVE = "✅"
FIRE_URL = "https://api.anthropic.com/v1/claude_code/routines/{}/fire"
FIRE_HEADERS = {
    "anthropic-beta": "experimental-cc-routine-2026-04-01",
    "anthropic-version": "2023-06-01",
    "Content-Type": "application/json",
}


def load_staff(path=STAFF_FILE):
    data = json.loads(path.read_text())
    mods = data["moderators"]
    ids = mods.values() if isinstance(mods, dict) else mods
    return int(data["owner"]), {int(i) for i in ids}


def should_handle_tag(author_id, author_is_bot, mentions_bot, owner_id, mod_ids):
    """Only allow-listed user ids count, never a role name alone."""
    return (mentions_bot and not author_is_bot
            and (author_id == owner_id or author_id in mod_ids))


def is_staff(author_id, owner_id, mod_ids):
    return author_id == owner_id or author_id in mod_ids


class Cooldown:
    """Members (not staff) get one answer per GAP seconds and PER_DAY a day."""
    GAP = 20
    PER_DAY = 30

    def __init__(self):
        self.last, self.days = {}, {}

    def allow(self, user_id, now):
        today = int(now // 86400)
        day, count = self.days.get(user_id, (today, 0))
        if day != today:
            count = 0
        if now - self.last.get(user_id, -1e9) < self.GAP or count >= self.PER_DAY:
            return False
        self.last[user_id] = now
        self.days[user_id] = (today, count + 1)
        return True


def is_approval(emoji, reactor_id, owner_id, message_author_id, bot_id, content):
    """The owner's ✅ on one of Race Control's own plan messages."""
    return (emoji == APPROVE and reactor_id == owner_id
            and message_author_id == bot_id
            and content.startswith((PLAN_MARK, REQUEST_MARK)))


def tag_body(channel_id, message_id, author_id):
    """Only ids go to Claude; Claude reads the message itself and checks the
    author again, so nothing typed in Discord can pretend to be staff."""
    return json.dumps({"text": (
        "Discord tag to handle.\n"
        f"channel={channel_id} message={message_id} author={author_id}")})


def approval_body(channel_id, plan_id, approver_id):
    return json.dumps({"text": (
        "Discord plan approved with the owner's checkmark.\n"
        f"channel={channel_id} plan={plan_id} approver={approver_id}")})


def plain(name):
    """Fancy channel names (bold letters, emoji, separators) to plain lowercase words."""
    text = unicodedata.normalize("NFKC", name)
    return "".join(c for c in text.lower() if c.isalnum() or c in " -_").strip(" -_")


def split_marker(text):
    """(kind, rest): kind is "CHANGE", "RESEARCH" or None when the quick model
    answered itself. rest is what follows the marker."""
    m = MARKER.search(text)
    if not m:
        return None, text
    return m.group(1), text[m.end():].strip()


# The quick model sometimes promises to look something up ("need to check that one
# for you") instead of writing RESEARCH. Nothing would follow, so such a reply is
# handed to Claude Code like RESEARCH.
PROMISES_CHECK = re.compile(
    r"\b(need|have|got) to (check|look|find)|\b(i'?ll|i will|let me|gonna) (check|look|find|dig)"
    r"|\b(check|look) (that|it|this) (one )?(up|for you)|get back to you|come back to you"
    r"|\b(moet|ga) .{0,20}(checken|nakijken|opzoeken|uitzoeken)|\bik (zoek|kijk) .{0,20}(op|na)\b"
    r"|even (checken|kijken|opzoeken)|kom (er )?(op )?terug", re.I)


def promises_check(text):
    return bool(PROMISES_CHECK.search(text))


# Briefing lines that only matter for some questions: line start -> words in the
# question or recent chat that bring the line in. Keeps quick answers under budget.
TOPIC_LINES = {
    "Joining:": re.compile(r"join|role|rol|channel|kanaal|onboard|member|lid|unlock|ping|notify", re.I),
    "Rules:": re.compile(r"rule|regel|allowed|mag ik|spam|promo|ban|kick|warn|incident|steward", re.I),
    # Buying words only (GreMi 2026-12-09): "no wheel knowledge" got the GREMI10 code
    "Partner:": re.compile(r"simgasm|\brig\b|\bseat|stoel|cockpit|discount|korting|\bcode\b|partner"
                           r"|\bbuy|kopen|\bkoop|upgrade|\bshop", re.I),
    "Weekly giveaway:": re.compile(r"giveaway|\bwin\b|winn|prize|prijs|gift ?card|entr|loot|draw"
                                   r"|trekking|prize hunter|vip|\bog\b|award|booster|\bsubs?\b", re.I),
}


# Questions about race results, on GreMi's stream or in real F1: the stream race
# summary (race-stats recent.txt) only loads for these
ASKS_STREAM_RACES = re.compile(
    r"\b(dnf\w*|retir\w*|crash\w*|won|wins?|winner|podium|fastest|standings|championship"
    r"|points?|punten|gewonnen|winnaar|races?|raced|race ?stats|uitslag|results?|leaderboard"
    r"|p[1-3]|last stream|vorige stream)\b", re.I)


# The quick model sometimes says it did something ("your EA ID's updated"), but it
# can't change anything (GreMi 2026-12-09). Such a reply is handed to Claude Code
# (staff) or becomes "a mod can help" (members) instead.
CLAIMS_DONE = re.compile(
    r"\b(i'?ve|i have|i)\s+(just\s+)?(updated|changed|fixed|added|removed|deleted|saved|noted|logged"
    r"|flagged|merged|renamed|linked|unlinked|corrected|edited)\b(?!\s+(nothing|anything))"
    r"|\b(it'?s|that'?s|your \w+(\s\w+)?'s)\s+(now\s+)?(all\s+)?"
    r"(updated|changed|fixed|sorted|merged|renamed|linked|corrected|saved|done)\b(?!\s+(after|every|each|daily|weekly|once|when))"
    r"|\b(is|are|has been|have been)\s+now\s+(updated|changed|fixed|merged|renamed|linked|corrected)\b"
    r"|\b(updated|changed|fixed|merged|renamed)\s+(it|that|them|your|you)\b"
    r"|\b(ik heb|heb ik)\b.{0,30}\b(aangepast|veranderd|gewijzigd|toegevoegd|verwijderd|opgeslagen)\b"
    r"|\bis (nu )?(aangepast|veranderd|gewijzigd)\b", re.I)


def claims_done(text):
    return bool(CLAIMS_DONE.search(text))


TIMESTAMP = re.compile(r"<t:(-?\d+)(?::[tTdDfFR])?>")


def unknown_times(reply, context):
    """Discord <t:...> times in the reply that appear nowhere in what the model was
    given: made up (1 Dec 2026 it gave a 2024 time for "the next stream")."""
    known = set(TIMESTAMP.findall(context))
    return [t for t in TIMESTAMP.findall(reply) if t not in known]


# Questions about how good someone is, or about records: the all-time stream race
# lines (race-stats league/alltime.json) load for these and for ASKS_STREAM_RACES
ASKS_DRIVER = re.compile(
    r"\b(fast\w*|slow\w*|quick\w*|snel\w*|best\w*|beste|goat\w*|dominant\w*|bottl\w*|consistent"
    r"|all[- ]?time|ever|ooit|record\w*|career|carri[eè]re|stats?|statistie\w*|who am i|wie ben ik"
    r"|am i good|ben ik goed|ranking|rank\w*)\b", re.I)
ASKS_TOP_DRIVERS = re.compile(
    r"\b(most|meeste|best\w*|beste|top|who|wie|record\w*|all[- ]?time|ever|ooit|leader\w*|goat\w*|ranking)\b", re.I)
GREMI_DRIVER = "ttv/gremi_gaming"


def alltime_lines(data, drivers, text, top=False, limit=6):
    """The all-time lines for the given driver names (asker, tagged members) plus
    drivers named in the text, at most `limit`, and the top-5 lines when `top`.
    data: race-stats league/alltime.json. Returns "" when there is nothing."""
    if not isinstance(data, dict):
        return ""
    table = data.get("drivers") or {}

    def squash(n):
        return re.sub(r"[^a-z0-9]", "", n.lower())
    keys = []
    for d in drivers:
        k = "gremi" if (d or "").lower() == GREMI_DRIVER else (d or "").lower()
        if k in table and k not in keys:
            keys.append(k)
    words = {squash(w) for w in re.findall(r"[\w\-\[\]/]+", text or "")}
    words = {w for w in words if len(w) >= 4}
    for k in table:
        sk = squash(re.sub(r"^\s*\[[^\]]*\]\s*", "", k))
        if len(sk) >= 4 and k not in keys and (sk in words or any(len(w) >= 5 and w in sk for w in words)):
            keys.append(k)
    lines = [table[k] for k in keys[:limit]]
    if top:
        lines += data.get("top") or []
    if not lines:
        return ""
    return "\n".join([data.get("about") or "All stream races"] + lines)


def briefing_for(briefing, text):
    """The briefing without topic lines the question and chat don't touch."""
    keep = []
    for line in briefing.splitlines():
        words = next((r for start, r in TOPIC_LINES.items() if line.startswith(start)), None)
        if words is None or words.search(text):
            keep.append(line)
    return "\n".join(keep)


def fit_context(fixed_tokens, earlier, chat, estimate, budget, keep_chat=2):
    """Trims to the token budget: our earlier answers go first, then the oldest
    chat, but the last `keep_chat` chat lines always stay so a follow-up like
    "check it" still has the conversation it follows. Returns (earlier, chat)."""
    chat = list(chat)

    def size():
        return fixed_tokens + estimate(earlier + "\n".join(chat))
    if size() > budget:
        earlier = ""
    while size() > budget and len(chat) > keep_chat:
        chat.pop(0)
    return earlier, chat


def change_request(requester_id, channel_id, jump_url, request):
    """The message Race Control posts in the change-requests channel."""
    request = " ".join(request.split())[:700] or "(see the linked message)"
    return (f"{REQUEST_MARK}\n"
            f"Requested by <@{requester_id}> in <#{channel_id}>: {jump_url}\n"
            f"> {request}\n"
            "GreMi, react \u2705 to approve. Claude then carries it out and replies here.")


def schedule_lines(streams, now, limit=5):
    """Upcoming streams as text for the quick model. streams: (start, end, title)
    with aware datetimes. Discord shows <t:...> in each reader's own time zone."""
    lines = []
    for start, end, title in sorted((s for s in streams if (s[1] or s[0]) > now),
                                    key=lambda s: s[0])[:limit]:
        live = " (LIVE NOW)" if start <= now else ""
        local = start.astimezone(TZ).strftime("%a %d %b %H:%M")
        lines.append(f"{local} Amsterdam time = <t:{int(start.timestamp())}:F>{live}: {title}")
    return lines


def needs_restart(changed_files):
    return any(RESTART_FILES.match(f) for f in changed_files)
