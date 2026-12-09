#!/usr/bin/env bash
# One-time setup of the giveaway backend on the Hetzner server that already runs
# live.gremigaming.com (live/bootstrap.sh). Run it as root on that server:
#   curl -fsSL https://raw.githubusercontent.com/gremigaming/race-control-stats/main/giveaway/setup.sh | bash
#
# It adds the race-giveaway service (giveaway/server.py, standard library only) from the same
# checkout in /opt/race-live, serves it at https://live.gremigaming.com/giveaway (no new DNS), and
# a timer that restarts the service when giveaway/ changes on GitHub (race-live-update pulls).
# The page itself is on GitHub Pages for now (GreMi 9 Dec): gremigaming.github.io/race-stats/giveaway.
# It asks for the Twitch login app and the Discord keys once. Safe to run again; add --keys
# to type the keys again.
#
# Later, for gremigaming.com: point its DNS here (A record, same IP as "live"), then run it with
# --domain; the backend moves to https://gremigaming.com/giveaway and serves the page there too.
set -euo pipefail

DIR=/opt/race-live
DATA=/var/lib/race-giveaway
ENV_FILE=/etc/race-giveaway.env
USER_NAME=race-live
HOST=gremigaming.com
LIVE=live.gremigaming.com
DOMAIN=0
for a in "$@"; do [ "$a" = "--domain" ] && DOMAIN=1; done

if [ "$(id -u)" != 0 ]; then echo "== Run this as root"; exit 1; fi
if [ ! -d "$DIR/.git" ]; then echo "== Set up the live server first (live/bootstrap.sh)"; exit 1; fi
sudo -u "$USER_NAME" git -C "$DIR" pull -q --ff-only || true
mkdir -p "$DATA"
chown "$USER_NAME:$USER_NAME" "$DATA"

touch "$ENV_FILE"
if ! grep -q '^DISCORD_BOT_TOKEN=.' "$ENV_FILE" || [ "${1:-}" = "--keys" ]; then
  echo "== Keys (what you paste stays hidden; right-click pastes)"
  echo "   Twitch: dev.twitch.tv > Your Console > Applications > the Race Control app (or a new one)."
  read -rp  "Twitch Client ID: " TWID </dev/tty
  read -rsp "Twitch Client Secret: " TWSECRET </dev/tty; echo
  echo "   Discord: discord.com/developers > Race Control > OAuth2 and Bot."
  read -rsp "Discord Client Secret (Race Control, OAuth2 page): " DCSECRET </dev/tty; echo
  read -rsp "Discord bot token (the same one the bot server uses): " DCBOT </dev/tty; echo
  sed -i '/^TWITCH_CLIENT_ID=/d;/^TWITCH_CLIENT_SECRET=/d;/^DISCORD_CLIENT_SECRET=/d;/^DISCORD_BOT_TOKEN=/d' "$ENV_FILE"
  printf 'TWITCH_CLIENT_ID=%s\nTWITCH_CLIENT_SECRET=%s\nDISCORD_CLIENT_SECRET=%s\nDISCORD_BOT_TOKEN=%s\n' \
    "$TWID" "$TWSECRET" "$DCSECRET" "$DCBOT" >> "$ENV_FILE"
fi
if [ "$DOMAIN" = 1 ]; then URL="https://$HOST"; else URL="https://$LIVE"; fi
sed -i '/^GIVEAWAY_URL=/d;/^GIVEAWAY_FRONT=/d' "$ENV_FILE"
printf 'GIVEAWAY_URL=%s\nGIVEAWAY_FRONT=https://gremigaming.github.io/race-stats/giveaway\n' "$URL" >> "$ENV_FILE"
grep -q '^GIVEAWAY_STATE=' "$ENV_FILE" || printf 'GIVEAWAY_STATE=%s/state.json\nGIVEAWAY_PORT=8110\n' "$DATA" >> "$ENV_FILE"
chown root:"$USER_NAME" "$ENV_FILE"
chmod 640 "$ENV_FILE"

echo "== The race-giveaway service"
cat > /etc/systemd/system/race-giveaway.service <<UNIT
[Unit]
Description=gremigaming.com giveaway site
After=network-online.target
Wants=network-online.target

[Service]
User=$USER_NAME
WorkingDirectory=$DIR
EnvironmentFile=$ENV_FILE
ExecStart=/usr/bin/python3 -m giveaway.server
Restart=always
RestartSec=5
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=$DATA
PrivateTmp=true

[Install]
WantedBy=multi-user.target
UNIT

# restart when giveaway/ changed since the last start (race-live-update pulls every 2 minutes)
cat > /usr/local/bin/race-giveaway-update <<UPDATE
#!/usr/bin/env bash
set -euo pipefail
cd $DIR
now=\$(sudo -u $USER_NAME git rev-parse HEAD)
last=\$(cat $DATA/deployed 2>/dev/null || echo "")
if [ "\$now" != "\$last" ]; then
  if [ -z "\$last" ] || [ -n "\$(sudo -u $USER_NAME git diff --name-only "\$last" "\$now" -- giveaway/ 2>/dev/null || echo changed)" ]; then
    systemctl restart race-giveaway
  fi
  echo "\$now" > $DATA/deployed
fi
UPDATE
chmod 755 /usr/local/bin/race-giveaway-update
cat > /etc/systemd/system/race-giveaway-update.service <<'UNIT'
[Unit]
Description=Restart the giveaway site after new code

[Service]
Type=oneshot
ExecStart=/usr/local/bin/race-giveaway-update
UNIT
cat > /etc/systemd/system/race-giveaway-update.timer <<'UNIT'
[Unit]
Description=Check for new giveaway code every 2 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=2min

[Install]
WantedBy=timers.target
UNIT

echo "== Caddy: https://$LIVE/giveaway"
mkdir -p /etc/caddy/conf.d /etc/caddy/sites.d
# inside the live.gremigaming.com site (live/bootstrap.sh imports conf.d there)
cat > /etc/caddy/conf.d/giveaway.caddy <<'CADDY'
handle /giveaway* {
	reverse_proxy 127.0.0.1:8110
}
CADDY
if [ "$DOMAIN" = 1 ]; then
cat > /etc/caddy/sites.d/gremigaming.caddy <<CADDY
$HOST, www.$HOST {
	@www host www.$HOST
	redir @www https://$HOST{uri} permanent
	encode gzip
	reverse_proxy 127.0.0.1:8110
}
CADDY
fi
# live/bootstrap.sh writes the Caddyfile; it keeps this import line too
grep -q 'sites.d' /etc/caddy/Caddyfile || printf '\nimport /etc/caddy/sites.d/*.caddy\n' >> /etc/caddy/Caddyfile
caddy validate --config /etc/caddy/Caddyfile >/dev/null

systemctl daemon-reload
systemctl enable -q --now race-giveaway race-giveaway-update.timer
systemctl restart race-giveaway
systemctl reload caddy || systemctl restart caddy

echo "== Waiting for the HTTPS certificate (up to a minute)"
ok=0
for _ in $(seq 1 12); do
  sleep 5
  if curl -fsS -o /dev/null --max-time 10 "$URL/giveaway/state.json"; then ok=1; break; fi
done
echo
if [ "$ok" = 1 ]; then
  echo "== Done: $URL/giveaway answers."
else
  echo "== Installed, but $URL/giveaway doesn't answer yet. Send Claude these lines (no keys in them):"
  journalctl -u race-giveaway -u caddy -n 15 --no-pager || true
fi
echo
echo "== Add these login return addresses (once):"
echo "   Twitch console, your app, OAuth Redirect URLs:  $URL/giveaway/auth/twitch/callback"
echo "   Discord developer portal, Race Control, OAuth2 > Redirects:  $URL/giveaway/auth/discord/callback"
echo
sudo -u "$USER_NAME" env $(grep -v '^#' "$ENV_FILE" | xargs) /usr/bin/python3 -m giveaway.server dock-url 2>/dev/null \
  | sed 's/^/== /' || true
echo "   (replace the OBS Lobby Dock address with it; keep the key private)"
