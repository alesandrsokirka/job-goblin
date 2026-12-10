#!/bin/bash
# Starts Job Agent in its own window. You can close this Terminal window afterwards.
SELF="$0"
# The desktop shortcut is a symlink created by Install.command with an absolute target.
if [ -L "$SELF" ]; then SELF="$(readlink "$SELF")"; fi
cd "$(dirname "$SELF")" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo 'Job Agent is not installed yet. Double-click Install.command first.'
  read -r -p 'Press Enter to close this window'
  exit 1
fi
mkdir -p logs
nohup .venv/bin/python app.py >> logs/launch.log 2>&1 &
disown
echo 'Job Goblin is starting. You can close this window.'
