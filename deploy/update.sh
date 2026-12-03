#!/bin/sh
# Put new code on this server and restart what changed. Usage: sh update.sh <git folder to take HEAD from>
# .env files stay untouched. A failed build stops here, with the old containers still running.
set -eu
APP="${APP_DIR:-$HOME/apps/livehunt}"
BE="$APP/live-simulator-be/StreamCartMicroservices/StreamCartMicroservices"

cd "$APP"
# refs/deployed is the last commit that went all the way through: a retry still warns about its migrations.
git rev-parse -q --verify refs/deployed >/dev/null || git update-ref refs/deployed HEAD
git fetch --quiet "$1" HEAD
path=${DEPLOY_BACKUP_PATH:-}
if [ -n "$path" ]; then
    # The literal path comes from a manual dispatch. Leave all other files and .env alone.
    case "$path" in /*|../*|*/../*|.env|*/.env) echo "Use a tracked source file relative to the repository." >&2; exit 1;; esac
    if [ "$(git cat-file -t "HEAD:$path" 2>/dev/null)" != blob ]; then
        echo "Backup path must name one tracked file." >&2; exit 1
    fi
    if ! git --literal-pathspecs diff --quiet HEAD -- "$path" || ! git --literal-pathspecs diff --cached --quiet -- "$path"; then
        # A stash can include unrelated index entries. Preserve their staging by stopping here.
        if ! git diff --cached --quiet -- . ":(exclude,literal)$path"; then
            echo "Other changes are staged on the VPS. Resolve them before backing up this file." >&2; exit 1
        fi
        git --literal-pathspecs stash push -m "LiveHunt pre-deploy $(git rev-parse --short FETCH_HEAD): $path" -- "$path"
        echo "VPS backup in $APP: $(git rev-parse --verify refs/stash)"
    fi
fi
# Explicit opt-in on the deployed commit. Ordinary deployments still stop on VPS edits.
overwrite=$(git log -1 --format='%(trailers:key=Deploy-Overwrite,valueonly)' FETCH_HEAD)
if [ "$overwrite" = "yes" ]; then
    git checkout -f -B main FETCH_HEAD
else
    git checkout -B main FETCH_HEAD
fi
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
# A mounted config file that changed is only seen by a new container. Its checksum is a label on the container,
# so compose compares with what is really running: also right after a failed deploy or a rollback.
CADDY_CONFIG_SUM=$(sha256sum "$APP/deploy/Caddyfile" | cut -d' ' -f1)
LIVEKIT_CONFIG_SUM=$(sha256sum "$APP/deploy/livekit.yaml" | cut -d' ' -f1)
export CADDY_CONFIG_SUM LIVEKIT_CONFIG_SUM
docker compose up -d
git update-ref refs/deployed HEAD
docker image prune -f
docker builder prune -f --filter until=168h
