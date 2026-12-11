#!/usr/bin/env bash
# Photo Evidence Builder launcher (macOS / Linux).
# First run creates a private Python environment in .venv and installs the
# dependencies; later runs start immediately.
cd "$(dirname "$0")" || exit 1

pause_and_exit() { echo; read -r -p "Press Enter to close..." _ || true; exit 1; }

PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3 python; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.9 or newer is required."
  echo "Install it from https://www.python.org/downloads/ and run this again."
  pause_and_exit
fi

if [ ! -x .venv/bin/python ]; then
  echo "First run: setting things up (about a minute)..."
  "$PY" -m venv .venv || { echo "Could not create a virtual environment (on Linux: sudo apt install python3-venv)."; pause_and_exit; }
fi
if ! cmp -s requirements.txt .venv/.installed 2>/dev/null; then
  .venv/bin/python -m pip install --disable-pip-version-check -q --upgrade pip
  .venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt || { echo "Installing dependencies failed (see above)."; pause_and_exit; }
  cp requirements.txt .venv/.installed
fi

exec .venv/bin/python app.py "$@"
