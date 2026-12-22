#!/usr/bin/env bash
# Commits the refreshed (encrypted) Tesla login so the next run can use it.
set -e
git config user.name "powerwall-bot"
git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
git add state/token.enc
git diff --cached --quiet && exit 0
git commit -m "Refresh Tesla login"
git push || { git pull --rebase origin main && git push; }
