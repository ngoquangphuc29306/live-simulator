#!/bin/sh
# Writes BE/.env on the server: random secrets are generated here, only the OpenAI key is typed.
# Nothing secret is printed. Run:  sh ~/apps/livehunt/deploy/make-env.sh
set -eu
PLATFORM_HOST=${PLATFORM_HOST:-livehunt-platform.duckdns.org}
AGENT_HOST=${AGENT_HOST:-livehunt-agent.duckdns.org}
SERVER_IP=${SERVER_IP:-52.220.212.76}

BE="$(cd "$(dirname "$0")/.." && pwd)/live-simulator-be/StreamCartMicroservices/StreamCartMicroservices"
ENV="$BE/.env"
if [ -e "$ENV" ]; then
  echo "$ENV already exists; not overwritten (the database was created with its passwords)." >&2
  exit 1
fi

printf 'OpenAI API key (hidden, then Enter): '
stty -echo 2>/dev/null || true; read -r OPENAI_API_KEY; stty echo 2>/dev/null || true; echo
[ -n "$OPENAI_API_KEY" ] || { echo "No key given." >&2; exit 1; }

rand() { openssl rand -hex 24; }
AGENT_SECRET=$(rand)

umask 077
cp "$BE/.env.example" "$ENV"
chmod 600 "$ENV"
# Later lines win over the empty ones copied from .env.example.
cat >> "$ENV" <<EOF

# --- demo server ---
COMPOSE_FILE=docker-compose.yml:docker-compose.local.yml:docker-compose.prod.yml
DEMO_MODE=true
PLATFORM_HOST=$PLATFORM_HOST
AGENT_HOST=$AGENT_HOST
POSTGRES_HOST=postgres
POSTGRES_DB=streamcart
POSTGRES_USER=streamcart
POSTGRES_PASSWORD=$(rand)
MONGO_CONNECTION_STRING=mongodb://mongo:27017/streamcart
RABBITMQ_HOST=rabbitmq
RABBITMQ_USERNAME=streamcart
RABBITMQ_PASSWORD=$(rand)
REDIS_PASSWORD=$(rand)
JWT_SECRET_KEY=$(rand)
JWT_ISSUER=streamcart
JWT_AUDIENCE=streamcart
JWT_EXPIRY_MINUTES=120
LIVEKIT_URL=http://livekit:7880
LIVEKIT_API_KEY=lk$(openssl rand -hex 6)
LIVEKIT_API_SECRET=$(rand)
LIVEKIT_EXTERNAL_IP=$SERVER_IP
LIVEKIT_PUBLIC_URL=wss://$PLATFORM_HOST
AGENT_APP_ID=livedeal
AGENT_CLIENT_SECRET=$AGENT_SECRET
AGENT_APP_SECRET_HASH=$(printf %s "$AGENT_SECRET" | sha256sum | cut -c1-64)
AGENT_APP_REDIRECT_URI=https://$AGENT_HOST/api/connect/callback
OPENAI_API_KEY=$OPENAI_API_KEY
TOKEN_ENC_KEY=$(openssl rand -base64 32 | tr '+/' '-_')
AGENT_DB_PASSWORD=$(rand)
EOF
echo "Wrote $ENV (readable only by you)."
