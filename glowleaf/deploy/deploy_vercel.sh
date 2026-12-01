#!/bin/bash
# Deploys Glowleaf to Vercel (team mesa-2a1a). Builds a clean folder with only what the app needs, reads secrets from
# the local env files (never printed), and passes them as deployment env vars.
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
BUILD="$HOME/glowleaf-creator-outreach"  # folder name = Vercel project name
KEYS="$HOME/API_KEYS.env"
mkdir -p "$BUILD"
rsync -a --delete --exclude '.vercel' --exclude '__pycache__' --exclude 'tests' --exclude 'data' \
  "$REPO/glowleaf" "$REPO/gmail_oauth" "$BUILD/"
rm -rf "$BUILD/glowleaf/deploy"
cp "$REPO/app.py" "$BUILD/app.py"
cp "$REPO/glowleaf/deploy/vercel.json" "$REPO/glowleaf/deploy/requirements.txt" "$BUILD/"

get() { grep -h "^$1=" "${@:2}" 2>/dev/null | tail -1 | cut -d= -f2-; }
ensure() {  # generate a random secret once and keep it in ~/API_KEYS.env
  if [ -z "$(get "$1" "$KEYS")" ]; then
    printf '\n# Glowleaf on Vercel · %s · added %s\n%s=%s\n' "$2" "$(date +%F)" "$1" "$(openssl rand -base64 24 | tr -d '/+=' )" >> "$KEYS"
  fi
}
# Dashboard is public (owner's choice, 2026-12-01). To protect it again, add back:
#   --env GLOWLEAF_APP_PASSWORD="$(get GLOWLEAF_APP_PASSWORD "$KEYS")"
ensure GLOWLEAF_CRON_SECRET "Vercel Cron bearer secret"
ensure GLOWLEAF_PUSH_TOKEN "Gmail push (Pub/Sub) webhook token"
TOPIC="${GLOWLEAF_PUBSUB_TOPIC:-projects/zippy-cab-516406-p4/topics/glowleaf-gmail}"

DOMAIN="${GLOWLEAF_DOMAIN:-glowleaf-creator-outreach-ebon.vercel.app}"
cd "$BUILD"
npx -y vercel@latest deploy --prod --yes --scope mesa-2a1a \
  --env GLOWLEAF_DATABASE_URL="$(get GLOWLEAF_DATABASE_URL "$REPO/.env")" \
  --env GEMINI_API_KEY="$(get GEMINI_API_KEY "$REPO/.env")" \
  --env GOOGLE_CLIENT_ID="$(get GOOGLE_CLIENT_ID "$HOME/.config/gmail_oauth/.env")" \
  --env GOOGLE_CLIENT_SECRET="$(get GOOGLE_CLIENT_SECRET "$HOME/.config/gmail_oauth/.env")" \
  --env TOKEN_ENCRYPTION_KEY="$(get TOKEN_ENCRYPTION_KEY "$HOME/.config/gmail_oauth/.env")" \
  --env GOOGLE_REDIRECT_URI="https://$DOMAIN/auth/google/callback" \
  --env CRON_SECRET="$(get GLOWLEAF_CRON_SECRET "$KEYS")" \
  --env GLOWLEAF_PUSH_TOKEN="$(get GLOWLEAF_PUSH_TOKEN "$KEYS")" \
  --env GLOWLEAF_PUBSUB_TOPIC="$TOPIC" \
  --env GLOWLEAF_RUN_WORKER=0 --env GLOWLEAF_SEND_MODE=draft
echo "DEPLOY DONE"
