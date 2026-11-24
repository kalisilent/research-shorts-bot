#!/usr/bin/env bash
# Boot a local SARAL AI backend (github.com/DemocratiseResearch/SARAL) on Ubuntu / WSL2.
# Needs: docker, go >= 1.25, uv, python3.11 (uv fetches it), ffmpeg, poppler-utils, texlive-xetex.
# Env:   GEMINI_API_KEY, SARVAM_API_KEY (required); SARAL_DIR, SARAL_REF, LOG_DIR (optional)
set -euo pipefail

: "${GEMINI_API_KEY:?set GEMINI_API_KEY}"
: "${SARVAM_API_KEY:?set SARVAM_API_KEY}"
SARAL_DIR="${SARAL_DIR:-$PWD/SARAL}"
SARAL_REF="${SARAL_REF:-98d9ff250a165c6c4d9758724538a37302517a45}"   # version this bot was built against
LOG_DIR="${LOG_DIR:-$PWD/saral-logs}"
mkdir -p "$LOG_DIR"

# ── 1. Code ───────────────────────────────────────────────────────────
if [ ! -d "$SARAL_DIR/.git" ]; then
  git clone --quiet https://github.com/DemocratiseResearch/SARAL.git "$SARAL_DIR"
fi
git -C "$SARAL_DIR" fetch --quiet --depth 1 origin "$SARAL_REF"
git -C "$SARAL_DIR" checkout --quiet FETCH_HEAD
cd "$SARAL_DIR/backend"

# ── 2. Postgres + Redis + fake Google Cloud Storage ──────────────────
docker compose up -d postgres redis fake-gcs
DB="postgresql://saral_app:localpassword@localhost:5433/saral"
for i in $(seq 60); do pg_isready -q -h localhost -p 5433 -U saral_app && break; sleep 2; done
for i in $(seq 60); do curl -sf http://localhost:4443/storage/v1/b >/dev/null && break; sleep 2; done
sleep 3   # let init.sql finish
curl -sf -X POST http://localhost:4443/storage/v1/b -H 'Content-Type: application/json' \
  -d '{"name":"saral-artifacts-local"}' >/dev/null || true
for f in migrations/0*.sql; do psql -q "$DB" -f "$f" >>"$LOG_DIR/migrations.log" 2>&1 || true; done

# ── 3. Config files ───────────────────────────────────────────────────
ENC_FILE="$SARAL_DIR/.keys_encryption_key"
[ -f "$ENC_FILE" ] || openssl rand -hex 32 >"$ENC_FILE"     # must be 64 hex chars (README says base64; code wants hex)
cat > .env.shared <<EOF
ENV=local
DATABASE_URL=$DB
REDIS_URL=redis://localhost:6380
STORAGE_BUCKET=saral-artifacts-local
STORAGE_EMULATOR_HOST=http://localhost:4443
GATEWAY_WEBHOOK_URL=http://localhost:8080
FRONTEND_BASE_URL=http://localhost:3000
GEMINI_API_KEY=$GEMINI_API_KEY
SARVAM_API_KEY=$SARVAM_API_KEY
GCP_PROJECT_ID=local
LLM_PROVIDER=gemini_api
TRANSLATION_PROVIDER=sarvam
EOF
cat > gateway/.env <<EOF
ENV=local
PORT=8080
DATABASE_URL=$DB
REDIS_URL=redis://localhost:6380
STORAGE_BUCKET=saral-artifacts-local
STORAGE_EMULATOR_HOST=http://localhost:4443
FRONTEND_BASE_URL=http://localhost:3000
GCP_PROJECT_ID=
KEYS_ENCRYPTION_KEY=$(cat "$ENC_FILE")
SARVAM_API_KEY=$SARVAM_API_KEY
GEMINI_API_KEY=$GEMINI_API_KEY
EOF
[ -f services/audio-gen/models.json ] || echo '[]' > services/audio-gen/models.json

# ── 4. Build ──────────────────────────────────────────────────────────
mkdir -p bin
(cd gateway && go build -o ../bin/gateway . && go build -o ../bin/seed_avatars ./cmd/seed_avatars)
(cd services/script-gen && go build -o ../../bin/script-gen .)
(cd services/audio-gen && go build -o ../../bin/audio-gen .)
export UV_LINK_MODE=copy
for svc in shared pdf-parser beamer ffmpeg-job; do (cd "services/$svc" && uv sync --quiet --python 3.11); done

# ── 5. Avatar images for reels ────────────────────────────────────────
(cd gateway && STORAGE_BUCKET=saral-artifacts-local STORAGE_EMULATOR_HOST=http://localhost:4443 ENV=local \
   ../bin/seed_avatars -src ./assets) >>"$LOG_DIR/seed.log" 2>&1

# ── 6. Start the 6 processes we need (poster worker skipped) ─────────
B="$SARAL_DIR/backend"
start() { local name=$1 dir=$2; shift 2; (cd "$dir" && nohup "$@" >"$LOG_DIR/$name.log" 2>&1 &); }
start gateway      "$B/gateway"              "$B/bin/gateway"
start script-gen   "$B/services/script-gen"  "$B/bin/script-gen"
start audio-gen    "$B/services/audio-gen"   "$B/bin/audio-gen"
start pdf-parser   "$B/services/pdf-parser"  .venv/bin/python worker.py
start latex-worker "$B/services/beamer"      .venv/bin/python worker.py
start ffmpeg-job   "$B/services/ffmpeg-job"  .venv/bin/python job.py

for i in $(seq 60); do
  if curl -sf http://localhost:8080/health >/dev/null; then echo "SARAL is up (logs in $LOG_DIR)"; exit 0; fi
  sleep 2
done
echo "SARAL gateway did not start; see $LOG_DIR/gateway.log" >&2
tail -50 "$LOG_DIR/gateway.log" >&2 || true
exit 1
