#!/usr/bin/env bash
# One-shot installer for an Oracle Cloud (Always Free) Ubuntu VM.
#
#   sudo bash deploy/oracle/setup.sh your-name.duckdns.org
#
# Installs Python + Caddy (automatic HTTPS), opens ports 80/443 in the VM
# firewall, runs the app as a locked-down systemd service and puts it behind
# https://<your domain>. Safe to re-run: it updates the code and keeps .env/data.
set -euo pipefail

DOMAIN="${1:-}"
if [[ -z "$DOMAIN" ]]; then
  echo "usage: sudo bash deploy/oracle/setup.sh <your-domain>   e.g. myname.duckdns.org" >&2
  exit 1
fi
[[ $EUID -eq 0 ]] || { echo "run with sudo" >&2; exit 1; }

SRC="$(cd "$(dirname "$0")/../.." && pwd)"   # the nifty-analyst folder
APP_DIR=/opt/nifty-analyst
APP_USER=nifty

echo "==> Timezone: Asia/Kolkata"
timedatectl set-timezone Asia/Kolkata || true

echo "==> Packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -q
apt-get install -y -q python3 python3-venv python3-pip rsync curl gnupg debian-keyring debian-archive-keyring apt-transport-https
if ! command -v caddy >/dev/null; then
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -q
  apt-get install -y -q caddy
fi

echo "==> VM firewall: allow 80/443"
# Oracle's Ubuntu images ship iptables rules that reject everything except SSH.
for port in 80 443; do
  if ! iptables -C INPUT -p tcp -m state --state NEW --dport "$port" -j ACCEPT 2>/dev/null; then
    reject_line=$(iptables -L INPUT --line-numbers -n | awk '/REJECT/ {print $1; exit}')
    if [[ -n "$reject_line" ]]; then
      iptables -I INPUT "$reject_line" -p tcp -m state --state NEW --dport "$port" -j ACCEPT
    else
      iptables -A INPUT -p tcp -m state --state NEW --dport "$port" -j ACCEPT
    fi
  fi
done
if command -v netfilter-persistent >/dev/null; then
  netfilter-persistent save
else
  apt-get install -y -q iptables-persistent && netfilter-persistent save
fi
if command -v ufw >/dev/null && ufw status | grep -q active; then ufw allow 80/tcp; ufw allow 443/tcp; fi

echo "==> App files -> $APP_DIR"
id -u "$APP_USER" >/dev/null 2>&1 || useradd --system --home-dir "$APP_DIR" --shell /usr/sbin/nologin "$APP_USER"
mkdir -p "$APP_DIR/data"
rsync -a --delete --exclude '.env' --exclude 'data/' --exclude '.venv/' --exclude '__pycache__/' \
      --exclude '.pytest_cache/' "$SRC/" "$APP_DIR/"

if [[ ! -f "$APP_DIR/.env" ]]; then
  cp "$APP_DIR/.env.example" "$APP_DIR/.env"
  PIN=$(shuf -i 100000-999999 -n 1)
  sed -i "s/^ACCESS_PIN=.*/ACCESS_PIN=$PIN/" "$APP_DIR/.env"
  NEW_PIN=$PIN
fi
chown -R "$APP_USER:$APP_USER" "$APP_DIR"
chmod 600 "$APP_DIR/.env"

echo "==> Python environment"
sudo -u "$APP_USER" python3 -m venv "$APP_DIR/.venv"
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install -q --upgrade pip
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

echo "==> systemd service"
sed "s#@APP_DIR@#$APP_DIR#g; s#@APP_USER@#$APP_USER#g" "$SRC/deploy/oracle/nifty-analyst.service" \
  > /etc/systemd/system/nifty-analyst.service
systemctl daemon-reload
systemctl enable nifty-analyst >/dev/null
systemctl restart nifty-analyst

echo "==> Caddy (HTTPS) for $DOMAIN"
sed "s#@DOMAIN@#$DOMAIN#g" "$SRC/deploy/oracle/Caddyfile" > /etc/caddy/Caddyfile
systemctl enable caddy >/dev/null
systemctl reload caddy || systemctl restart caddy

sleep 3
if curl -fsS -o /dev/null http://127.0.0.1:8000/pin; then app_ok="running"; else app_ok="NOT responding (see: journalctl -u nifty-analyst -n 50)"; fi

cat <<MSG

========================================================================
 Nifty Analyst is $app_ok
 Open on your phone:   https://$DOMAIN
$( [[ -n "${NEW_PIN:-}" ]] && echo " Your PIN:             $NEW_PIN   (change it in $APP_DIR/.env)" )

 Next:
  1. Edit keys:        sudo nano $APP_DIR/.env
  2. Redirect URLs:    Zerodha  https://$DOMAIN/kite/callback
                       Dhan     https://$DOMAIN/dhan/callback
  3. Apply changes:    sudo systemctl restart nifty-analyst
  Logs:                journalctl -u nifty-analyst -f
  Update later:        cd ~/AITest && git pull && sudo bash nifty-analyst/deploy/oracle/setup.sh $DOMAIN
========================================================================
MSG
