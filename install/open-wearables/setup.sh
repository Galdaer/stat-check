#!/bin/sh
# Writes .env, with passwords of its own, for the compose.yml beside it.
#   sh setup.sh https://my-server.tail1234.ts.net
set -eu
cd "$(dirname "$0")"
at="${1:-}"
at="${at%/}"
case "$at" in
  https://*:* | https:// | https://*/* | *[!A-Za-z0-9.:/-]*) echo "Give the address only, such as https://my-server.tail1234.ts.net" >&2; exit 1 ;;
  https://*.*) ;;
  *) echo "Give this computer's secure address, such as https://my-server.tail1234.ts.net" >&2; exit 1 ;;
esac
if [ -e .env ]; then
  echo ".env is already there. Change it by hand: new passwords would lock you out." >&2
  exit 1
fi
random() { od -An -tx1 -N"$1" /dev/urandom | tr -d ' \n'; }
password=$(random 12)
umask 077
cat > .env <<END
# Made by setup.sh. Keep it private.
API_BASE_URL=$at:8443
FRONTEND_URL=$at:8444
CORS_ORIGINS=["$at:8444"]
ENVIRONMENT=production
SECRET_KEY=$(random 32)
ADMIN_EMAIL=me@example.com
ADMIN_PASSWORD=$password
DB_HOST=db
DB_NAME=open-wearables
DB_USER=open-wearables
DB_PASSWORD=$(random 24)
REDIS_HOST=redis

# From each brand you use. Then start it again.
OURA_CLIENT_ID=
OURA_CLIENT_SECRET=
WHOOP_CLIENT_ID=
WHOOP_CLIENT_SECRET=
POLAR_CLIENT_ID=
POLAR_CLIENT_SECRET=
WITHINGS_CLIENT_ID=
WITHINGS_CLIENT_SECRET=
END
echo "Saved. To sign in there: me@example.com, password $password"
