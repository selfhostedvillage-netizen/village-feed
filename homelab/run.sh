#!/usr/bin/env bash
# Daily Village Feed runner for the homelab backup.
# Pulls the latest state from GitHub, posts if today's digest is not already
# up, then commits and pushes updated state so GitHub Actions sees it too.
# If git push is not configured, the post still happens and state is kept locally.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

# Load the webhook from .env when the script is run by hand (systemd already
# injects it via EnvironmentFile). Never print the value.
if [[ -z "${DISCORD_WEBHOOK_URL:-}" && -f "$ROOT/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT/.env"
  set +a
fi

if [[ -d "$ROOT/.git" ]]; then
  # Stash any leftover local state so a pull is not blocked, then restore it.
  stashed=0
  if ! git diff --quiet -- seen.json members.json last_posted.json \
     || ! git diff --cached --quiet -- seen.json members.json last_posted.json; then
    if git stash push -m "village-feed pre-pull" -- seen.json members.json last_posted.json >/dev/null; then
      stashed=1
    fi
  fi
  if git pull --rebase; then
    echo "Updated from GitHub."
  else
    echo "Warning: could not pull from GitHub. Continuing with local files." >&2
    echo "If GitHub already posted today and last_posted.json is stale, this run could post again." >&2
  fi
  if [[ "$stashed" -eq 1 ]]; then
    git stash pop >/dev/null || true
  fi
fi

python3 "$ROOT/digest.py" --post

if [[ ! -d "$ROOT/.git" ]]; then
  echo "Not a git checkout; state saved locally only."
  exit 0
fi

git add seen.json members.json last_posted.json
if git diff --staged --quiet; then
  echo "No state changes to commit."
  exit 0
fi

if git commit -m "Update village-feed state for $(date +%F)"; then
  if git push; then
    echo "Pushed updated state to GitHub."
  else
    echo "Posted, and saved state locally, but could not push to GitHub." >&2
    echo "That's OK — the digest already went out. Set up a push remote when you can so the two runners stay in sync." >&2
  fi
else
  echo "Could not commit state (is git user.name / user.email set?). State files are still updated on disk." >&2
fi
