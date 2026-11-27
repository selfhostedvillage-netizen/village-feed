#!/usr/bin/env bash
# Install the Village Feed digest as a user systemd timer on Pop!_OS / Ubuntu.
# Clones or updates the repo in ~/shv-village-feed, stores the webhook in a
# mode-600 .env file, and enables a daily 10:00 AM local timer.
set -euo pipefail

DEST="${HOME}/shv-village-feed"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPO_URL="${1:-}"

if ! command -v python3 >/dev/null 2>&1; then
  echo "python3 is not installed. On Pop!_OS / Ubuntu:  sudo apt install python3"
  exit 1
fi
if ! command -v git >/dev/null 2>&1; then
  echo "git is not installed. On Pop!_OS / Ubuntu:  sudo apt install git"
  exit 1
fi

# Discover the origin URL from the checkout this script was run from.
if [[ -z "$REPO_URL" ]]; then
  REPO_URL="$(git -C "$REPO_DIR" remote get-url origin 2>/dev/null || true)"
fi

if [[ "$REPO_DIR" != "$DEST" ]]; then
  if [[ -d "$DEST/.git" ]]; then
    echo "Updating existing checkout at $DEST"
    git -C "$DEST" pull --rebase
  elif [[ -e "$DEST" ]]; then
    if [[ -f "$DEST/digest.py" ]]; then
      echo "Using existing files at $DEST (not a git checkout)."
    else
      echo "Refusing to overwrite $DEST, which already exists and does not look like this project."
      exit 1
    fi
  else
    if [[ -z "$REPO_URL" ]]; then
      echo "I need the GitHub repo URL to clone into $DEST."
      echo "Usage:  $0 git@github.com:SelfHostedVillage/village-feed.git"
      echo "Or: clone the repo into $DEST yourself, then run  $DEST/homelab/install.sh"
      exit 1
    fi
    echo "Cloning into $DEST"
    git clone "$REPO_URL" "$DEST"
  fi
else
  echo "Installing from $DEST"
  if [[ -d "$DEST/.git" ]]; then
    git -C "$DEST" pull --rebase || echo "Warning: git pull failed; continuing with the local checkout." >&2
  fi
fi

# Prompt for the webhook without echoing it. Keep an existing .env if present.
ENV_FILE="$DEST/.env"
if [[ -f "$ENV_FILE" ]]; then
  echo "A webhook env file already exists at $ENV_FILE (contents are not shown)."
  read -r -p "Keep the existing file? [Y/n] " keep
  keep="${keep:-Y}"
  if [[ ! "$keep" =~ ^[Yy]$ ]]; then
    rm -f "$ENV_FILE"
  fi
fi
if [[ ! -f "$ENV_FILE" ]]; then
  echo "Paste the Discord webhook URL. Typing is hidden, and it will not be printed back."
  read -r -s -p "Webhook URL: " WEBHOOK
  printf '\n'
  if [[ ! "$WEBHOOK" =~ ^https://(discord|discordapp)\.com/api/webhooks/ ]]; then
    unset WEBHOOK
    echo "That does not look like a Discord webhook URL. Nothing was written."
    exit 1
  fi
  umask 077
  printf 'DISCORD_WEBHOOK_URL=%s\n' "$WEBHOOK" > "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  unset WEBHOOK
  echo "Saved the webhook to $ENV_FILE (mode 600). This file is gitignored."
fi
chmod 600 "$ENV_FILE" 2>/dev/null || true

chmod +x "$DEST/digest.py" "$DEST/homelab/run.sh" "$DEST/homelab/install.sh"

UNIT_DIR="${HOME}/.config/systemd/user"
mkdir -p "$UNIT_DIR"
cp "$DEST/homelab/village-feed.service" "$UNIT_DIR/village-feed.service"
cp "$DEST/homelab/village-feed.timer" "$UNIT_DIR/village-feed.timer"

systemctl --user daemon-reload
systemctl --user enable --now village-feed.timer
echo
systemctl --user status village-feed.timer --no-pager || true

echo
echo "Installed. The digest will run every day at 10:00 AM local time."
echo "It pulls from GitHub first, so if GitHub Actions already posted at 8 AM PT, this run will skip."
echo
echo "Useful commands:"
echo "  journalctl --user -u village-feed -n 50    # recent logs"
echo "  systemctl --user start village-feed.service  # run once now (still skips if already posted today)"
echo "  systemctl --user disable --now village-feed.timer  # pause"
echo
echo "If this computer is not always logged in, run this once so the timer"
echo "still fires after you log out:"
echo "  sudo loginctl enable-linger $USER"
