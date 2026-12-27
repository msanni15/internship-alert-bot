#!/bin/bash
# Sets up the Mac's Workday check: its own clone, Python environment and
# launchd schedule (every 3 hours, and after the Mac wakes).
set -euo pipefail
label=local.internship-workday
base="$HOME/Library/Application Support/InternshipWorkday"
plist="$HOME/Library/LaunchAgents/$label.plist"

mkdir -p "$base"
[ -d "$base/repo" ] || git clone https://github.com/msanni15/internship-alert-bot.git "$base/repo"
# Apple's Python. Workday's Cloudflare rejected Homebrew Python 3.14 on this Mac.
[ -d "$base/repo/.venv" ] || /usr/bin/python3 -m venv "$base/repo/.venv"
"$base/repo/.venv/bin/pip" install --quiet -r "$base/repo/requirements.txt"

cat > "$plist" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key><array>
    <string>/bin/bash</string><string>$base/repo/tools/run_workday_snapshot.sh</string>
  </array>
  <key>StartInterval</key><integer>10800</integer>
  <key>RunAtLoad</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$base/log.txt</string>
  <key>StandardErrorPath</key><string>$base/log.txt</string>
</dict></plist>
P
plutil -lint "$plist"
launchctl bootout "gui/$(id -u)/$label" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$plist"
echo "Installed. Log: $base/log.txt"
