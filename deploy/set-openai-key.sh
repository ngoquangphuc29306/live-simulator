#!/bin/sh
# Replaces the OpenAI key on the server: checks it with OpenAI first, saves it, restarts the Agent.
# The key is typed hidden, never printed and never on a command line.  Run:  sh ~/apps/livehunt/deploy/set-openai-key.sh
set -eu
BE="$(cd "$(dirname "$0")/.." && pwd)/live-simulator-be/StreamCartMicroservices/StreamCartMicroservices"
ENV="$BE/.env"
[ -f "$ENV" ] || { echo "No $ENV: run make-env.sh first." >&2; exit 1; }

printf 'OpenAI API key (hidden, then Enter): '
stty -echo 2>/dev/null || true; read -r KEY; stty echo 2>/dev/null || true; echo
KEY=$(printf %s "$KEY" | tr -d "[:space:]\"'")
case $KEY in
  sk-*) ;;
  *) echo "That does not start with sk-. Nothing changed." >&2; exit 1 ;;
esac

code=$(printf 'header = "Authorization: Bearer %s"\n' "$KEY" |
  curl -s -m 30 -o /dev/null -w '%{http_code}' -K - https://api.openai.com/v1/models/gpt-5.4-mini || true)
[ "$code" = 200 ] || { echo "OpenAI answered $code, so the key was not saved." >&2; exit 1; }

umask 077
grep -v '^OPENAI_API_KEY=' "$ENV" > "$ENV.new"
printf 'OPENAI_API_KEY=%s\n' "$KEY" >> "$ENV.new"
mv "$ENV.new" "$ENV"
cd "$BE" && docker compose up -d agent 2>&1 | grep -v LIVEKIT_KEYS
echo "Key accepted by OpenAI and saved. The Agent was restarted."
