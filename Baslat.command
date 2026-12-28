#!/bin/bash
# Double-click to start the virtual rig. Installs what is needed on the first start.
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo "Ilk acilis: gerekli paketler kuruluyor (internet gerekir)..."
  python3 -m venv .venv && ./.venv/bin/pip install -q -r sunucu/requirements.txt || exit 1
fi
if curl -s -o /dev/null "http://localhost:${DEMO_PORT:-5070}/duzenek"; then
  echo "Zaten acik."; open "http://localhost:${DEMO_PORT:-5070}/duzenek"; exit 0
fi
exec ./.venv/bin/python demo.py "$@"
