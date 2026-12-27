#!/bin/bash
# Run by launchd on the Mac from a dedicated clone. Checks Workday and publishes
# the result to its own branch, which only ever holds one commit.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== $(date)"
git fetch --quiet origin main
git merge --quiet --ff-only origin/main

.venv/bin/python -W ignore workday_snapshot.py | grep -v 'searching Workday'

blob=$(git hash-object -w workday_snapshot.json)
tree=$(printf '100644 blob %s\tworkday_snapshot.json\n' "$blob" | git mktree)
commit=$(git commit-tree "$tree" -m "Workday snapshot")
git push --quiet --force origin "$commit:refs/heads/workday-snapshot"
echo "Published."
