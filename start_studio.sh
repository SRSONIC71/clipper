#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

echo ""
echo "============================================================"
echo "  VICECLIPS STUDIO (Open Source MIT - por srs71)"
echo "  Shorts, TikToks y Reels 1080x1920 Gratis en tu equipo"
echo "============================================================"
echo ""

PY_BIN="${PYTHON:-}"
if [ -z "$PY_BIN" ]; then
  for cand in python3.12 python3.13 python3.11 python3.10 python3 python; do
    if command -v "$cand" >/dev/null 2>&1; then
      PY_BIN="$cand"
      break
    fi
  done
fi

if [ -z "$PY_BIN" ]; then
  echo "[X] Instala Python 3.10+ primero (https://www.python.org/downloads/)."
  exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "[1/2] Creando entorno virtual .venv con $PY_BIN (solo la primera vez)..."
  "$PY_BIN" -m venv .venv
fi

if ! .venv/bin/python -c "import fastapi, uvicorn, cv2, PIL, faster_whisper, yt_dlp" >/dev/null 2>&1; then
  echo "[2/2] Instalando dependencias..."
  .venv/bin/python -m pip install --upgrade pip >/dev/null
  .venv/bin/python -m pip install -r requirements.txt
fi

export PUBLIC_SESSIONS="${PUBLIC_SESSIONS:-0}"

(
  for _ in $(seq 1 45); do
    if curl -fsS "http://127.0.0.1:8765/api/health" >/dev/null 2>&1; then
      if command -v xdg-open >/dev/null 2>&1; then xdg-open "http://127.0.0.1:8765" >/dev/null 2>&1 || true; fi
      if command -v open >/dev/null 2>&1; then open "http://127.0.0.1:8765" || true; fi
      break
    fi
    sleep 0.7
  done
) &

echo "[OK] Abriendo ViceClips Studio en http://127.0.0.1:8765 ..."
exec .venv/bin/python -m uvicorn backend.app:app --host 127.0.0.1 --port 8765
