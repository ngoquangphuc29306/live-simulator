#!/bin/sh
# Saves the Appwrite settings on the server after checking that the key can read the bucket.
# The key is typed hidden and never put on a command line.  Run:  sh ~/apps/livehunt/deploy/set-appwrite.sh
set -eu
BE="$(cd "$(dirname "$0")/.." && pwd)/live-simulator-be/StreamCartMicroservices/StreamCartMicroservices"
ENV="$BE/.env"
[ -f "$ENV" ] || { echo "No $ENV: run make-env.sh first." >&2; exit 1; }

ask() { printf '%s: ' "$1" >&2; read -r value; printf %s "$value" | tr -d "[:space:]\"'"; }
ENDPOINT=$(ask "API endpoint as your project shows it [https://sgp.cloud.appwrite.io/v1]")
ENDPOINT=${ENDPOINT:-https://sgp.cloud.appwrite.io/v1}
ENDPOINT=${ENDPOINT%/}
PROJECT=$(ask "Project ID")
BUCKET=$(ask "Bucket ID")
stty -echo 2>/dev/null || true
KEY=$(ask "API key (hidden)")
stty echo 2>/dev/null || true
echo
[ -n "$PROJECT" ] && [ -n "$BUCKET" ] && [ -n "$KEY" ] || { echo "All values are needed. Nothing changed." >&2; exit 1; }

code=$(printf 'header = "X-Appwrite-Project: %s"\nheader = "X-Appwrite-Key: %s"\n' "$PROJECT" "$KEY" |
  curl -s -m 30 -o /dev/null -w '%{http_code}' -K - "$ENDPOINT/storage/buckets/$BUCKET/files" || true)
[ "$code" = 200 ] || { echo "Appwrite answered $code, so nothing was saved." >&2; exit 1; }

# The web shows pictures from any Appwrite Cloud region.
case $ENDPOINT in
  https://*.cloud.appwrite.io/*) ;;
  *) echo "Warning: not an Appwrite Cloud endpoint; next.config.ts must allow its host." >&2 ;;
esac

umask 077
grep -v '^APPWRITE_' "$ENV" > "$ENV.new"
printf 'APPWRITE_ENDPOINT=%s\nAPPWRITE_PROJECT_ID=%s\nAPPWRITE_BUCKET_ID=%s\nAPPWRITE_API_KEY=%s\n' \
  "$ENDPOINT" "$PROJECT" "$BUCKET" "$KEY" >> "$ENV.new"
mv "$ENV.new" "$ENV"
cd "$BE" && docker compose up -d account-service product-service api-gateway web 2>&1 | grep -v LIVEKIT_KEYS
echo "Appwrite accepted the key. Settings saved and services restarted."
