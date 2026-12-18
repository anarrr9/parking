#!/usr/bin/env bash
# İşlək mühitə qarşı sürətli yoxlama. İstifadə: BASE=http://localhost:8000 bash scripts/smoke_test.sh
set -euo pipefail
BASE="${BASE:-http://localhost:8000}"

echo "== /health =="
curl -fsS "$BASE/health"; echo

echo "== /stats tokensiz 401 gözlənilir =="
code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/stats")
echo "HTTP $code"
[ "$code" = "401" ] || { echo "XƏTA: /stats qorunmur!"; exit 1; }

echo "== /spots =="
curl -fsS "$BASE/spots" | head -c 300; echo
echo "OK"
