#!/usr/bin/env sh
# Start Dos AI. Reads .env if present (local use); on a host, settings come from its environment.
set -e
cd "$(dirname "$0")"
if [ -f .env ]; then set -a; . ./.env; set +a; fi
: "${PORT:=8000}"
FLAGS=""
if [ "${TRUST_PROXY:-1}" = "1" ]; then FLAGS="--proxy-headers --forwarded-allow-ips=*"; fi
# one worker on purpose: the model queue, rate limits and chat files are per process
exec python -m uvicorn main:app --host 0.0.0.0 --port "$PORT" $FLAGS
