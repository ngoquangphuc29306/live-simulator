#!/bin/sh
# Put new code on this server and restart what changed. Usage: sh update.sh <git folder to take HEAD from>
# .env files stay untouched. A failed build stops here, with the old containers still running.
set -eu
APP="${APP_DIR:-$HOME/apps/livehunt}"
BE="$APP/live-simulator-be/StreamCartMicroservices/StreamCartMicroservices"

cd "$APP"
# refs/deployed is the last commit that went all the way through: a retry after a failure compares against it.
git rev-parse -q --verify refs/deployed >/dev/null || git update-ref refs/deployed HEAD
git fetch --quiet "$1" HEAD
# No -f: edits made by hand on the server stop the deploy instead of being thrown away.
git checkout -B main FETCH_HEAD
changed=$(git diff --name-only refs/deployed HEAD)
if echo "$changed" | grep -q '/Migrations/'; then
    echo "::warning::This change has database migrations. They are NOT applied automatically (deploy/README.md, Database)."
fi

cd "$BE"
# One at a time to spare memory; unchanged services come from the cache.
for s in account-service shop-service product-service cart-service order-service livestream-service \
         agent-api-service api-gateway web agent; do
    docker compose build "$s"
done
docker compose up -d
# A mounted config file that changed is only seen by a new container.
case "$changed" in *deploy/Caddyfile*) docker compose up -d --force-recreate caddy ;; esac
case "$changed" in *deploy/livekit.yaml*) docker compose up -d --force-recreate livekit ;; esac
git update-ref refs/deployed HEAD
docker image prune -f
docker builder prune -f --filter until=168h
