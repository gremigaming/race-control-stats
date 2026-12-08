#!/usr/bin/env bash
# One-time setup of gremigaming.com (the giveaway site) on the Hetzner server that already runs
# live.gremigaming.com (live/bootstrap.sh). Run it as root on that server:
#   curl -fsSL https://raw.githubusercontent.com/gremigaming/race-control-stats/main/giveaway/setup.sh | bash
#
# It adds the race-giveaway service (giveaway/server.py, standard library only) from the same
# checkout in /opt/race-live, a Caddy site for gremigaming.com and www.gremigaming.com, and a
# timer that restarts the service when giveaway/ changes on GitHub (race-live-update pulls).
# It asks for the Twitch login app and the Discord keys once. Safe to run again; add --keys
# to type the keys again.
#
# Before running it: in Cloudflare DNS add an A record "gremigaming.com" (and a CNAME "www" ->
# gremigaming.com) pointing to this server's IP, the same IP the "live" record uses.
set -euo pipefail

DIR=/opt/race-live
DATA=/var/lib/race-giveaway
ENV_FILE=/etc/race-giveaway.env
USER_NAME=race-live
HOST=gremigaming.com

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
grep -q '^GIVEAWAY_URL=' "$ENV_FILE" || printf 'GIVEAWAY_URL=https://%s\nGIVEAWAY_STATE=%s/state.json\nGIVEAWAY_PORT=8110\n' "$HOST" "$DATA" >> "$ENV_FILE"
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

echo "== Caddy: https://$HOST"
mkdir -p /etc/caddy/sites.d
cat > /etc/caddy/sites.d/gremigaming.caddy <<CADDY
$HOST, www.$HOST {
	@www host www.$HOST
	redir @www https://$HOST{uri} permanent
	encode gzip
	reverse_proxy 127.0.0.1:8110
}
CADDY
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
  if curl -fsS -o /dev/null --max-time 10 "https://$HOST/healthz"; then ok=1; break; fi
done
echo
if [ "$ok" = 1 ]; then
  echo "== Done: https://$HOST/giveaway is live."
else
  echo "== Installed, but https://$HOST doesn't answer yet. Check in Cloudflare DNS that the"
  echo "   gremigaming.com record points to this server. If it has an orange cloud, make it grey"
  echo "   (DNS only), wait a minute, run this script again, then switch it back to orange."
  journalctl -u race-giveaway -u caddy -n 15 --no-pager || true
fi
echo
echo "== Add these login return addresses (once):"
echo "   Twitch console, your app, OAuth Redirect URLs:  https://$HOST/giveaway/auth/twitch/callback"
echo "   Discord developer portal, Race Control, OAuth2 > Redirects:  https://$HOST/giveaway/auth/discord/callback"
echo
sudo -u "$USER_NAME" env $(grep -v '^#' "$ENV_FILE" | xargs) /usr/bin/python3 -m giveaway.server dock-url 2>/dev/null \
  | sed 's/^/== /' || true
echo "   (replace the OBS Lobby Dock address with it; keep the key private)"
