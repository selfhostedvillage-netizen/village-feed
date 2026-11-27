# Village Feed — daily Discord digest, running on its own

This is the Self Hosted Village daily news digest for the `#village-feed` Discord channel. It is a small Python 3 script with no extra packages. Once it is set up, it does not need the assistant to be online.

**GitHub Actions is the main runner** (every day at 8:00 AM Pacific). **Your Pop!_OS homelab is the backup** (every day at 10:00 AM local time). After a successful post, the script writes today's Pacific date into `last_posted.json`. The next run the same day sees that file and exits without posting, so the two machines cannot double-post. The homelab also `git pull`s before it runs, so it usually already has GitHub's `last_posted.json` by 10 AM.

`last_posted.json` is currently dated **2026-11-27**, because today's digest already went out from the old box routine. A first test run today will therefore skip (use `--force` only if you really want a second post).

## 1. Create a private repo and push this folder

In the **SelfHostedVillage** GitHub organization, create a **private** repository (for example `village-feed`). Private matters: the repo holds the dedupe history, and you do not want the webhook to ever land here by accident.

On a computer that has this folder:

```bash
cd digest-standalone
git init
git add .
git status          # confirm .webhook and any .env file are NOT listed
git commit -m "Add standalone Village Feed digest"
git remote add origin git@github.com:SelfHostedVillage/village-feed.git
git branch -M main
git push -u origin main
```

Do not commit `.webhook` or any `.env` file. Both are in `.gitignore` on purpose. The Discord webhook URL is a secret: anyone who has it can post to `#village-feed`.

## 2. Add the repo secret

In the GitHub repo: **Settings → Secrets and variables → Actions → New repository secret**.

- Name: `DISCORD_WEBHOOK_URL`
- Value: the Village Feed webhook URL (the same one in the original `.webhook` file)

## 3. Run the workflow once by hand

Open the repo on GitHub: **Actions → Village Feed → Run workflow**. This confirms the secret works, Python runs, and (if it actually posts) that state gets committed back. If `last_posted.json` is already today, the run will succeed and skip the post. That is the guard doing its job.

GitHub then runs it every day at **16:00 UTC** (8:00 AM PST, or 9:00 AM PDT in the summer).

**Note:** GitHub turns off scheduled workflows if a repo has no activity for 60 days. A successful daily post commits the updated `last_posted.json` (and usually `seen.json` / `members.json`), which keeps the schedule alive. If the digest ever goes quiet for two months, open **Actions** and run the workflow once by hand to start the clock again.

## 4. Set it up on the homelab (backup)

On your Pop!_OS machine, with git and python3 installed:

```bash
git clone git@github.com:SelfHostedVillage/village-feed.git ~/shv-village-feed
# If you use HTTPS instead of SSH, that's fine too.
~/shv-village-feed/homelab/install.sh
```

The installer will:

- Update `~/shv-village-feed`
- Ask you to paste the webhook URL (typing is hidden; it is written to `~/shv-village-feed/.env` with permissions `600`, and is not committed)
- Install a **user** systemd service and a timer that fires at **10:00 AM local time**
- Turn the timer on, with `Persistent=true` so a missed run (machine asleep at 10 AM) runs when it next wakes

If this computer is not always logged in, run this once so the timer still fires after you log out:

```bash
sudo loginctl enable-linger "$USER"
```

`install.sh` will remind you of that.

The homelab script pulls from GitHub, runs `digest.py --post`, and if it actually posted, commits and pushes the updated state files so GitHub sees them. If `git push` is not set up, the Discord post still goes out and the state is kept locally.

Because GitHub runs at 8 AM PT and the homelab pulls at 10 AM, the guard should skip the homelab run on any day GitHub already succeeded.

## 5. Check logs, pause, or run once

On the homelab:

```bash
journalctl --user -u village-feed -n 50           # recent logs
journalctl --user -u village-feed -f              # follow
systemctl --user start village-feed.service       # run once now (still skips if already posted today)
systemctl --user disable --now village-feed.timer # pause the daily backup
systemctl --user enable --now village-feed.timer  # resume
```

On GitHub: **Actions → Village Feed** shows each run. To pause the main runner, disable the workflow on that page. To post anyway on a day that already posted, do not use the workflow as-is; SSH to the homelab and run `python3 ~/shv-village-feed/digest.py --post --force` (this is the only way to bypass the guard).

## Reddit, sources, and the old box routine

The script is Python 3 standard library only (3.9+; 3.12 is what GitHub uses). It reads the webhook from `DISCORD_WEBHOOK_URL` first, then from a `.webhook` file next to `digest.py`, so the original box routine still works the same way.

**Reddit sources may be blocked from GitHub's servers** (that is common from datacenter IPs). They are more likely to work from your home connection, which is one reason the homelab backup is useful. Other sources (Lemmy, Hacker News, GitHub, selfh.st, CISA, and so on) still run from GitHub.

**Turn off the old box routine** (`shv-village-feed-daily-digest`, which ran `digest.py` from the assistant's computer around 8 AM PT) once GitHub Actions is posting successfully. That old copy has its own `seen.json` and does not share `last_posted.json` with this repo, so it can still post a second copy of the same day's digest until it is disabled.

## Files

| File | What it is |
|---|---|
| `digest.py` | The digest script. `--dry-run` prints only; `--post` posts; `--force` bypasses the once-a-day guard |
| `seen.json` | Dedupe history (entries older than 30 days are dropped) |
| `members.json` | Last Discord member count, for the "new members" line |
| `last_posted.json` | Pacific date of the last successful post |
| `.github/workflows/village-feed.yml` | GitHub Actions schedule + manual run |
| `homelab/install.sh` | One-time setup on Pop!_OS |
| `homelab/run.sh` | What the timer runs each day |
| `homelab/village-feed.service` / `.timer` | systemd user units |
| `sample-digest.md` | Example of a real dry-run (2026-11-26) |

Options for `digest.py` are unchanged: `--hours N`, `--only reddit,lemmy`, `--ignore-seen`, `--mark-seen`, `--json`. If nothing new is found, it usually posts nothing (so the homelab can still try later that day). If there are no headlines but the member count went up, it posts a short member-only update and records the day as posted.
