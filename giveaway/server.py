"""gremigaming.com: the giveaway site (Hetzner, behind Caddy, next to live.gremigaming.com).

    /giveaway                    the site (style C, Rev Lights); ?demo shows sample data
    /giveaway/overlay            OBS browser source, layout C (?v for the TikTok vertical canvas)
    /giveaway/privacy, /terms    the policies the TikTok and Google app reviews link to
    /giveaway/state.json         the bar, feed, board and draw (shown names only)
    /giveaway/me.json            the logged-in viewer: linked platforms, points, tickets
    /giveaway/auth/twitch        Log in with Twitch (OAuth, no scopes: id and name only)
    /giveaway/auth/discord       Connect Discord (identify; roles are read with the bot)
    POST /giveaway/api/code      a one-time "!login 1234" code for YouTube or TikTok chat
    POST /giveaway/api/join      sign up for the draw from the site
    POST /giveaway/api/ping      the Giveaway Ping role on or off
    POST /giveaway/api/bot       Race Control on the bot server: Twitch and YouTube events in,
                                 chat messages and follow/subscription checks out
                                 (Authorization: Bearer <bot key>)
    POST /giveaway/api/dock      GreMi's OBS Lobby Dock: TikTok events in (TikFinity), TikTok
                                 messages out, and Draw now (X-Dock-Key: <dock key>)

Both keys are made from the Discord bot secret (engine.derived_key), which the bot server
has too, so nothing extra is copied between the servers. The dock address with its key:
python3 -m giveaway.server dock-url

State: one JSON file (GIVEAWAY_STATE). Discord messages and roles go out from here
(DISCORD_BOT_TOKEN). Standard library only. Run: python3 -m giveaway.server
"""
import hmac
import json
import logging
import os
import pathlib
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from giveaway import engine

HERE = pathlib.Path(__file__).resolve().parent
SITE = HERE / "site"
PORT = int(os.environ.get("GIVEAWAY_PORT", "8110"))
BASE = os.environ.get("GIVEAWAY_URL", "https://gremigaming.com").rstrip("/")
# the page may also be served elsewhere (GreMi 9 Dec: on GitHub Pages until gremigaming.com runs);
# it then sends its login as the X-Giveaway-Token header instead of a cookie
FRONT = os.environ.get("GIVEAWAY_FRONT", "").rstrip("/")
# the Discord login's return address: our own, or the staff page's registered /callback (it passes it on)
DC_CALLBACK = os.environ.get("GIVEAWAY_DISCORD_CALLBACK", "")


def origin_of(url):
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}" if parts.netloc else ""


ORIGINS = {o for o in (origin_of(BASE), origin_of(FRONT)) if o}
STATE = os.environ.get("GIVEAWAY_STATE", "/var/lib/race-giveaway/state.json")
TW_ID = os.environ.get("TWITCH_CLIENT_ID", "")
TW_SECRET = os.environ.get("TWITCH_CLIENT_SECRET", "")
DC_ID = os.environ.get("DISCORD_CLIENT_ID", "1532679389429502012")
DC_SECRET = os.environ.get("DISCORD_CLIENT_SECRET", "")
DC_BOT = os.environ.get("DISCORD_BOT_TOKEN", "")
BOT_KEY = os.environ.get("GIVEAWAY_BOT_KEY") or (engine.derived_key(DC_BOT, "bot") if DC_BOT else "")
DOCK_KEY = os.environ.get("GIVEAWAY_DOCK_KEY") or (engine.derived_key(DC_BOT, "dock") if DC_BOT else "")
COOKIE = "gw"
COOKIE_DAYS = 60
TICK = 2
UA = "DiscordBot (https://github.com/gremigaming/race-control-stats, 1.0)"
PAGES = {"/giveaway": "index.html", "/giveaway/": "index.html", "/giveaway/overlay": "overlay.html",
         "/giveaway/privacy": "privacy.html", "/giveaway/terms": "terms.html"}
CORS = {"Access-Control-Allow-Origin": "*"}
log = logging.getLogger("giveaway")
store = engine.Store(STATE, os.environ.get("GIVEAWAY_CONFIG", engine.CONFIG))


# ---------------------------------------------------------------- outside calls

def http(url, data=None, headers=None, method=None, form=False):
    body = None
    headers = dict(headers or {})
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode()
            headers["Content-Type"] = "application/json"
    headers.setdefault("User-Agent", UA)
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=15) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


def discord_bot(path, data=None, method=None):
    return http("https://discord.com/api/v10" + path, data,
                {"Authorization": f"Bot {DC_BOT}"}, method)


def member_roles(cfg, user_id):
    try:
        m = discord_bot(f"/guilds/{cfg['discord']['guild']}/members/{user_id}")
        return [int(r) for r in m.get("roles", [])], True
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return [], False
        raise


_ping_role = {}


def ping_role(cfg, create=False):
    """The Giveaway Ping role id (made the first time someone turns the ping on)."""
    guild = cfg["discord"]["guild"]
    if guild in _ping_role:
        return _ping_role[guild]
    name = cfg["discord"]["ping_role_name"]
    for r in discord_bot(f"/guilds/{guild}/roles"):
        if r["name"] == name:
            _ping_role[guild] = r["id"]
            return r["id"]
    if not create:
        return None
    r = discord_bot(f"/guilds/{guild}/roles", {"name": name, "mentionable": False}, "POST")
    _ping_role[guild] = r["id"]
    return r["id"]


def deliver_discord(cfg, items):
    for item in items:
        text = item["text"]
        role = None
        if "{ping}" in text:
            role = ping_role(cfg)
            text = text.replace("{ping}", f"<@&{role}>" if role else "")
        discord_bot(f"/channels/{cfg['discord']['channel']}/messages",
                    {"content": text.strip(), "allowed_mentions": {"roles": [role] if role else []}}, "POST")


# ---------------------------------------------------------------- background

def loop():
    while True:
        try:
            cfg = store.cfg()
            with store.edit() as s:
                now = time.time()
                engine.tick(s, cfg, now)
                engine.clean(s, now)
                discord_items = engine.take(s, "discord") if cfg.get("enabled") and DC_BOT else []
            if discord_items:
                try:
                    deliver_discord(cfg, discord_items)
                except Exception as e:  # the message is lost rather than repeated
                    log.warning("Discord message not sent: %s", e)
        except Exception:
            log.exception("tick")
        time.sleep(TICK)


# ---------------------------------------------------------------- handlers

def bot_events(s, cfg, events):
    """Race Control's Twitch and YouTube events (bot/giveaway_link.py)."""
    for ev in events:
        k, t = ev.get("type"), float(ev.get("t") or time.time())
        if k == "chat":
            engine.chat(s, cfg, ev["p"], str(ev["uid"]), ev.get("name"), ev.get("text", ""), t,
                        tt_role=ev.get("follow_role"))
        elif k == "sub":
            engine.sub(s, cfg, str(ev["uid"]), ev.get("name"), str(ev.get("tier") or "1000"),
                       int(ev.get("count") or 1), t, gift=bool(ev.get("gift")))
        elif k == "bits":
            engine.bits(s, cfg, str(ev["uid"]), ev.get("name"), int(ev["amount"]), t)
        elif k == "follow":
            engine.follow(s, cfg, ev["p"], str(ev["uid"]), ev.get("name"), t)
        elif k == "likes":
            engine.likes(s, cfg, str(ev["uid"]), ev.get("name"), int(ev.get("count") or 0), t)
        elif k == "watch":
            engine.watch(s, cfg, [(str(u), n) for u, n in ev.get("viewers", [])], float(ev["minutes"]), t)
        elif k == "live":
            engine.live(s, cfg, bool(ev["live"]), t)
        elif k == "check":
            engine.check_result(s, cfg, ev["key"], ev["idkey"], ev.get("answer"))
        elif k == "draw":  # GreMi typed !draw in his own Twitch chat (only works while sign-up is open)
            engine.draw_now(s, cfg, t)


class Handler(BaseHTTPRequestHandler):
    server_version = "gremigaming"

    def log_message(self, fmt, *args):
        pass

    def send(self, code, body, ctype="text/html; charset=utf-8", headers=None):
        raw = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        headers = dict(headers or {})
        origin = self.headers.get("Origin")
        if origin in ORIGINS and "Access-Control-Allow-Origin" not in headers:
            headers["Access-Control-Allow-Origin"] = origin
            headers["Vary"] = "Origin"
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def json(self, data, code=200, headers=None):
        self.send(code, json.dumps(data, ensure_ascii=False), "application/json", headers)

    def redirect(self, to, headers=None):
        self.send_response(302)
        self.send_header("Location", to)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def cookies(self):
        c = SimpleCookie()
        c.load(self.headers.get("Cookie", ""))
        return {k: v.value for k, v in c.items()}

    def token(self):
        return self.headers.get("X-Giveaway-Token") or self.cookies().get(COOKIE, "")

    def set_cookie(self, name, value, days=COOKIE_DAYS):
        return (f"{name}={value}; Path=/giveaway; Max-Age={days * 86400}; HttpOnly; Secure; SameSite=Lax")

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 256 * 1024:
            raise ValueError("too big")
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw or b"{}")

    def same_site(self):
        origin = self.headers.get("Origin")
        return origin is None or origin in ORIGINS

    # ------------------------------------------------ GET
    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(url.query)
        cfg = store.cfg()
        try:
            if url.path == "/":
                return self.redirect("/giveaway")
            if url.path in PAGES:
                return self.send(200, (SITE / PAGES[url.path]).read_text(encoding="utf-8"))
            if url.path == "/giveaway/state.json":
                with store.lock:
                    data = engine.public(store.load(), cfg, time.time())
                data["twitch_oauth"] = bool(TW_ID)  # without a Twitch app, Twitch logs in with a chat code too
                return self.json(data, headers={"Access-Control-Allow-Origin": "*"})
            if url.path == "/giveaway/me.json":
                with store.lock:
                    data = engine.me(store.load(), cfg, self.token())
                return self.json(data)
            if url.path == "/giveaway/auth/twitch":
                return self.oauth_start("twitch", q)
            if url.path == "/giveaway/auth/discord":
                if not (self.token() or q.get("t")):
                    return self.redirect(self.page(q.get("front") == ["1"], "#link"))
                return self.oauth_start("discord", q)
            if url.path in ("/giveaway/auth/twitch/callback", "/giveaway/auth/discord/callback"):
                try:
                    return self.oauth_finish(url.path.split("/")[3], q)
                except Exception as e:  # login refused or Twitch/Discord down: back to the page, not a 500
                    print(f"giveaway: login failed ({type(e).__name__})", flush=True)
                    front = self.cookies().get("gwstate", "").split(".")[1:2] == ["1"]
                    return self.redirect(self.page(front, "#link" if front else "?login=failed#link"))
            if url.path == "/giveaway/logout":
                with store.edit() as s:
                    s["sessions"].pop(self.token(), None)
                return self.redirect("/giveaway", {"Set-Cookie": self.set_cookie(COOKIE, "", 0)})
            if url.path == "/giveaway/api/tickets":  # staff: every entrant's tickets (dock key)
                if not DOCK_KEY or not hmac.compare_digest(self.headers.get("X-Dock-Key", ""), DOCK_KEY):
                    return self.json({"error": "key"}, 403)
                with store.lock:
                    data = engine.ticket_list(store.load(), cfg)
                return self.json(data)
            if url.path == "/healthz":
                return self.send(200, "ok", "text/plain")
            return self.send(404, "Not found", "text/plain")
        except Exception:
            log.exception("GET %s", url.path)
            return self.send(500, "Something went wrong", "text/plain")

    def page(self, front, tail, token=None):
        """Where a login ends: the page on GitHub Pages (with the login token once) or here."""
        if front and FRONT:
            return FRONT + "/" + (f"?t={urllib.parse.quote(token)}" if token else "") + tail
        return "/giveaway" + tail

    def oauth_start(self, which, q):
        nonce = secrets.token_urlsafe(16)
        front = "1" if q.get("front") == ["1"] else "0"
        tok = q.get("t", [""])[0][:64]
        back = DC_CALLBACK if which == "discord" and DC_CALLBACK else f"{BASE}/giveaway/auth/{which}/callback"
        if which == "twitch":
            if not TW_ID:
                return self.send(503, "Twitch login isn't set up yet", "text/plain")
            to = "https://id.twitch.tv/oauth2/authorize?" + urllib.parse.urlencode(
                {"client_id": TW_ID, "redirect_uri": back, "response_type": "code", "scope": "",
                 "state": nonce, "force_verify": "false"})
        else:
            to = "https://discord.com/oauth2/authorize?" + urllib.parse.urlencode(
                {"client_id": DC_ID, "redirect_uri": back, "response_type": "code", "scope": "identify",
                 "state": nonce, "prompt": "none"})
        flow = ".".join([nonce, front, tok])
        return self.redirect(to, {"Set-Cookie": f"gwstate={flow}; Path=/; Max-Age=600; HttpOnly; Secure; SameSite=Lax"})

    def oauth_finish(self, which, q):
        nonce, front, flow_token = (self.cookies().get("gwstate", "").split(".", 2) + ["", "", ""])[:3]
        front = front == "1"
        if not nonce or not hmac.compare_digest(nonce, q.get("state", [""])[0]) or "code" not in q:
            return self.redirect(self.page(front, "#link" if front else "?login=failed#link"))
        code = q["code"][0]
        back = DC_CALLBACK if which == "discord" and DC_CALLBACK else f"{BASE}/giveaway/auth/{which}/callback"
        cfg = store.cfg()
        token = flow_token or self.token()
        headers = {}
        if which == "twitch":
            tok = http("https://id.twitch.tv/oauth2/token", {
                "client_id": TW_ID, "client_secret": TW_SECRET, "code": code,
                "grant_type": "authorization_code", "redirect_uri": back}, form=True)
            user = http("https://api.twitch.tv/helix/users", headers={
                "Client-Id": TW_ID, "Authorization": f"Bearer {tok['access_token']}"})["data"][0]
            with store.edit() as s:
                if not token or token not in s["sessions"]:
                    token = engine.new_session(s, time.time())
                    headers["Set-Cookie"] = self.set_cookie(COOKIE, token)
                engine.link(s, token, f"tw:{user['id']}", user.get("display_name") or user["login"], time.time())
        else:
            tok = http("https://discord.com/api/oauth2/token", {
                "client_id": DC_ID, "client_secret": DC_SECRET, "code": code,
                "grant_type": "authorization_code", "redirect_uri": back}, form=True)
            user = http("https://discord.com/api/v10/users/@me",
                        headers={"Authorization": f"Bearer {tok['access_token']}"})
            roles, member = member_roles(cfg, user["id"]) if DC_BOT else ([], False)
            with store.edit() as s:
                acc = engine.session_acc(s, token)
                if not acc:
                    return self.redirect(self.page(front, "#link"))
                a = s["accounts"][acc]
                old = a.get("discord") or {}
                a["discord"] = {"id": user["id"], "name": user.get("global_name") or user["username"],
                                "roles": roles, "member": member, "ping": bool(old.get("ping")),
                                "checked": time.time()}
        return self.redirect(self.page(front, "#tickets", token) if front else "/giveaway?login=ok#tickets", headers)

    def do_OPTIONS(self):  # the OBS dock and the GitHub Pages copy are served from other addresses
        self.send(204, b"", "text/plain", dict(CORS, **{"Access-Control-Allow-Methods": "GET, POST",
                                                        "Access-Control-Allow-Headers": "Content-Type, X-Dock-Key, X-Giveaway-Token",
                                                        "Access-Control-Max-Age": "86400"}))

    # ------------------------------------------------ POST
    def do_POST(self):
        url = urllib.parse.urlsplit(self.path)
        cfg = store.cfg()
        try:
            data = self.body()
            if url.path == "/giveaway/api/bot":
                if not BOT_KEY or not hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {BOT_KEY}"):
                    return self.json({"error": "key"}, 403)
                if not cfg.get("enabled"):
                    return self.json({"enabled": False, "out": {}})
                with store.edit() as s:
                    bot_events(s, cfg, data.get("events", []))
                    out = {d: engine.take(s, d) for d in ("twitch", "youtube", "jobs")}
                return self.json({"enabled": True, "out": out})
            if url.path == "/giveaway/api/dock":
                if not DOCK_KEY or not hmac.compare_digest(self.headers.get("X-Dock-Key", ""), DOCK_KEY):
                    return self.json({"error": "key"}, 403, CORS)
                if not cfg.get("enabled"):
                    return self.json({"enabled": False, "out": {}}, headers=CORS)
                with store.edit() as s:
                    events = [dict(ev, p="tt") for ev in data.get("events", [])]
                    bot_events(s, cfg, events)
                    drew = engine.draw_now(s, cfg, time.time()) if data.get("draw") else None
                    out = {"tiktok": engine.take(s, "tiktok")}
                    pub = engine.public(s, cfg, time.time())
                return self.json({"enabled": True, "out": out, "drew": drew, "state": pub}, headers=CORS)
            if not self.same_site():
                return self.json({"error": "origin"}, 403)
            if url.path == "/giveaway/api/code":
                plat = data.get("platform")
                if plat not in ("tw", "yt", "tt"):
                    return self.json({"error": "platform"}, 400)
                headers = {}
                with store.edit() as s:
                    token = self.token()
                    if not token or token not in s["sessions"]:
                        token = engine.new_session(s, time.time())
                        headers["Set-Cookie"] = self.set_cookie(COOKIE, token)
                    code = engine.make_code(s, cfg, token, plat, time.time())
                return self.json({"code": code, "minutes": cfg["login_code_minutes"], "token": token}, headers=headers)
            if url.path == "/giveaway/api/logout":
                with store.edit() as s:
                    s["sessions"].pop(self.token(), None)
                return self.json({"ok": True}, headers={"Set-Cookie": self.set_cookie(COOKIE, "", 0)})
            if url.path == "/giveaway/api/join":
                with store.edit() as s:
                    acc = engine.session_acc(s, self.token())
                    if not acc:
                        return self.json({"error": "login"}, 401)
                    self.refresh_roles(s, cfg, acc)
                    res = engine.signup(s, cfg, acc, time.time())
                    me = engine.me(s, cfg, self.token())
                return self.json({"result": res, "me": me})
            if url.path == "/giveaway/api/ping":
                with store.edit() as s:
                    acc = engine.session_acc(s, self.token())
                    disc = (s["accounts"].get(acc) or {}).get("discord") if acc else None
                    if not disc:
                        return self.json({"error": "discord"}, 400)
                    want = bool(data.get("on"))
                    uid = disc["id"]
                try:
                    role = ping_role(cfg, create=want)
                    if role:
                        discord_bot(f"/guilds/{cfg['discord']['guild']}/members/{uid}/roles/{role}",
                                    method="PUT" if want else "DELETE")
                except urllib.error.HTTPError as e:
                    if e.code == 404:
                        return self.json({"error": "not_member"}, 400)
                    raise
                with store.edit() as s:
                    acc = engine.session_acc(s, self.token())
                    s["accounts"][acc]["discord"]["ping"] = want
                return self.json({"ping": want})
            return self.json({"error": "not found"}, 404)
        except Exception:
            log.exception("POST %s", url.path)
            return self.json({"error": "server"}, 500)

    def refresh_roles(self, s, cfg, acc):
        """Discord roles are read again at sign-up, so the boost is current (at most every 10 min)."""
        disc = s["accounts"][acc].get("discord")
        if not disc or not DC_BOT or time.time() - disc.get("checked", 0) < 600:
            return
        try:
            disc["roles"], disc["member"] = member_roles(cfg, disc["id"])
            disc["checked"] = time.time()
        except Exception as e:
            log.warning("roles: %s", e)


def start():
    """Run in the background of another process (the staff page on the bot server)."""
    threading.Thread(target=loop, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log.info("giveaway backend on :%s for %s", PORT, BASE)
    return srv


def main():
    import sys
    if sys.argv[1:] == ["dock-url"]:
        print(f"Lobby Dock address: https://<staff server>.sslip.io/dock?gkey={DOCK_KEY}")
        return
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    threading.Thread(target=loop, daemon=True).start()
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    log.info("giveaway site on :%s for %s", PORT, BASE)
    srv.serve_forever()


if __name__ == "__main__":
    main()
