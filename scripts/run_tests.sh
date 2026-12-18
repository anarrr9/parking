#!/usr/bin/env bash
# Testləri SQLite üzərində işlədir (Postgres tələb olunmur).
set -euo pipefail
cd "$(dirname "$0")/../backend"

if [ ! -d .venv ]; then
  python3 -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate

pip install -q -r requirements.txt -r requirements-dev.txt
pytest -q "$@"
