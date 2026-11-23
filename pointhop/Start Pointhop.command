#!/bin/bash
# Double-click this file to start Pointhop. Close this window to stop it.
cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1 || ! python3 -c "import sys" >/dev/null 2>&1; then
  echo "Python isn't installed yet."
  echo "A macOS window should appear asking to install developer tools: click Install,"
  echo "wait for it to finish, then double-click Start Pointhop again."
  xcode-select --install 2>/dev/null
  read -n 1 -s -r -p "Press any key to close."
  exit 1
fi

# First run: make a private Python setup for Pointhop and install what it needs.
if [ ! -d ".venv" ]; then
  echo "First start: setting things up (about a minute)..."
  python3 -m venv .venv || { echo "Setup failed."; read -n 1 -s -r; exit 1; }
  .venv/bin/pip install --quiet --upgrade pip
  .venv/bin/pip install --quiet -r requirements.txt || { echo "Couldn't install Flask. Check your internet connection."; read -n 1 -s -r; exit 1; }
fi

echo "Pointhop is running. Your browser will open in a moment."
echo "Keep this window open while you use it; close it to stop Pointhop."
(sleep 2 && open "http://127.0.0.1:5050") &
.venv/bin/python app.py
