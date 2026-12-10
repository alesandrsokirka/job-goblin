#!/bin/bash
# Job Agent installer for macOS: Python environment, packages, browser for
# job-board searches, desktop shortcut. The local AI is set up inside the app.
cd "$(dirname "$0")" || exit 1
ROOT="$(pwd)"
step() { printf '\n\033[36m==> %s\033[0m\n' "$1"; }
fail() { printf '\n\033[31mSetup stopped: %s\033[0m\n' "$1"; read -r -p 'Press Enter to close this window'; exit 1; }

find_python() {
  local candidates=(
    /Library/Frameworks/Python.framework/Versions/3.13/bin/python3
    /Library/Frameworks/Python.framework/Versions/3.12/bin/python3
    /Library/Frameworks/Python.framework/Versions/3.11/bin/python3
    /opt/homebrew/bin/python3 /usr/local/bin/python3
  )
  # /usr/bin/python3 asks to install developer tools when they are missing; only use it when present.
  if xcode-select -p >/dev/null 2>&1; then candidates+=(/usr/bin/python3); fi
  for py in "${candidates[@]}"; do
    if [ -x "$py" ] && "$py" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
      echo "$py"; return 0
    fi
  done
  return 1
}

echo 'Job Goblin setup'
echo 'This takes about 5-10 minutes. Keep this window open.'

step 'Checking for Python'
PY="$(find_python)"
if [ -z "$PY" ]; then
  echo 'Python 3.10 or newer was not found. Downloading the official Python 3.12 installer...'
  PKG="/tmp/python-3.12.10-macos11.pkg"
  curl -fL --progress-bar -o "$PKG" 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-macos11.pkg' || fail 'Could not download Python. Check your internet connection.'
  open "$PKG"
  echo 'The Python installer has opened. Click through it (Continue, Agree, Install).'
  read -r -p 'When it says "The installation was successful", press Enter here... '
  PY="$(find_python)" || true
  [ -n "$PY" ] || fail 'Python was not found after installation. Install Python 3.12 from python.org, then run Install again.'
fi
echo "Using $PY"

step 'Creating the app environment'
if [ ! -x .venv/bin/python ]; then "$PY" -m venv .venv || fail 'Could not create the Python environment'; fi

step 'Installing app packages'
.venv/bin/python -m pip install --disable-pip-version-check -q -r requirements-lock.txt \
  || fail 'Package installation failed. Check your internet connection and run Install again.'

step 'Installing the browser used for job-board searches'
.venv/bin/python -m playwright install chromium \
  || echo 'Browser download failed; Indeed search will be skipped until Install is run again.'

step 'Creating a desktop shortcut'
chmod +x "Job Agent.command" Install.command 2>/dev/null
ln -sf "$ROOT/Job Agent.command" "$HOME/Desktop/Job Goblin.command"

step 'Done'
echo 'Job Goblin is installed and will open now.'
echo 'Next time, double-click "Job Goblin" on your desktop.'
"$ROOT/Job Agent.command" >/dev/null 2>&1
read -r -p 'Press Enter to close this window'
