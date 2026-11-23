#!/bin/bash
# Double-click to run Pointhop so your phone can use it (through Tailscale).
# Keeps your Mac awake while this window is open. Close the window to stop.
cd "$(dirname "$0")"

if ! command -v python3 >/dev/null 2>&1 || ! python3 -c "import sys" >/dev/null 2>&1; then
  echo "Python isn't installed yet. Click Install in the window that appears, then try again."
  xcode-select --install 2>/dev/null
  read -n 1 -s -r -p "Press any key to close."
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "First start: setting things up (about a minute)..."
  python3 -m venv .venv && .venv/bin/pip install --quiet --upgrade pip && \
    .venv/bin/pip install --quiet -r requirements.txt || { echo "Setup failed. Check your internet."; read -n 1 -s -r; exit 1; }
fi

# A password so only you can open it. Made once and kept in the file .password.
if [ ! -f ".password" ]; then
  LC_ALL=C tr -dc 'a-z2-9' </dev/urandom | head -c 12 > .password
fi
export APP_PASSWORD="$(cat .password)"
export POINTHOP_HOST="0.0.0.0"

TS="/Applications/Tailscale.app/Contents/MacOS/Tailscale"
NAME=""
if [ -x "$TS" ]; then
  NAME="$("$TS" status --json 2>/dev/null | python3 -c 'import sys,json; print(json.load(sys.stdin)["Self"]["DNSName"].split(".")[0])' 2>/dev/null)"
  IP="$("$TS" ip -4 2>/dev/null | head -1)"
fi

echo ""
echo "=============================================="
if [ -n "$NAME" ]; then
  echo " On your phone (with Tailscale turned on), open:"
  echo "     http://$NAME:5050"
  [ -n "$IP" ] && echo "  or http://$IP:5050"
else
  echo " Tailscale isn't running on this Mac. Install it from tailscale.com,"
  echo " sign in, then close this window and start again."
fi
echo ""
echo " Password: $APP_PASSWORD   (the username can be anything)"
echo "=============================================="
echo ""
echo "Keep this window open. Your Mac will stay awake until you close it."
caffeinate -i .venv/bin/python app.py
