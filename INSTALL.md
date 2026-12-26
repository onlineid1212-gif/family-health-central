# Install — Family Health Central on ZimaOS

Repo: https://github.com/onlineid1212-gif/family-health-central (private,
code only — never health data or secrets).

## Step 1 — Add the build workflow (one time, GitHub website)

Muse's GitHub access cannot write workflow files, so add this one file
yourself:

1. Open the repo → **Add file → Create new file**.
2. File name: `.github/workflows/build.yml`
3. Paste the contents of `.github/workflows/build.yml` from this folder
   (Onyx will give you the exact text in chat).
4. Commit. GitHub Actions builds the Docker image to
   `ghcr.io/onlineid1212-gif/family-health-central:latest` (about a minute;
   check the **Actions** tab goes green).

## Step 2 — Make the image package public (one time)

Packages from a private repo start private, so ZimaOS cannot pull yet:

1. GitHub profile → **Packages** → `family-health-central`.
2. **Package settings** → Danger Zone → **Change visibility → Public**.
   The repo stays private; the image contains only code.

## Step 3 — Install on ZimaOS (custom app)

1. ZimaOS home → **+** (custom install) → paste `docker-compose.yml`
   from this repo.
2. Before saving, change `SECRET_KEY` to a long random string of your
   own. Leave `TELEGRAM_BOT_TOKEN` empty for now (Step 5).
3. Install. Open `http://192.168.1.2:8090`.

If the image pull fails with a mirror error (known ZimaOS GHCR mirror
issue, same as Personal Money Hub), open the ZimaOS terminal and run:

```bash
sudo docker pull ghcr.io/onlineid1212-gif/family-health-central:latest
```

Then reinstall from the app tile (Manage → Save).

## Step 4 — First-run setup

1. Open `http://192.168.1.2:8090` → create your **admin** account.
2. Add the 4 family members; give each a login username/password if they
   will use it themselves. Member login sees only their own records.
3. Add your dog in the Pets section.
4. Upload one lab report and check the review screen values before saving.

## Step 5 — Telegram reminders (optional, recommended)

1. In Telegram, open **@BotFather** → `/newbot` → pick a name and username
   (must end in `bot`). BotFather gives you a token.
2. Paste the token in the app: **Reminders → Settings → Telegram**
   (admin), or set `TELEGRAM_BOT_TOKEN` in the compose file and restart.
   Never send the token in chat to anyone.
3. Each member: app shows a one-time connect code → member opens your
   bot in Telegram, taps **Start**, sends the code. Done — dose reminders
   arrive with Taken/Snooze/Skip buttons.
4. **One phone for everything (optional):** Reminders → Telegram →
   **Central Telegram** → Connect central phone → send the one-time code
   (valid 30 minutes) to the bot from that phone. It then receives all
   family reminders; members can still connect their own Telegram too.
   Use Send test message to verify, toggle off or Disconnect anytime.

## Updates

Onyx pushes code to GitHub → Actions rebuilds the image → on ZimaOS run
`sudo docker pull ghcr.io/onlineid1212-gif/family-health-central:latest`
then Manage → Save on the tile. Your `./data` folder (database + reports)
is untouched by updates.

## Backup

In the app (admin): **More → Backup** downloads a zip of database +
uploads. Telegram token / session key / connect codes are removed from
the zip, but it still contains full family health data — store it
safely (it is not passphrase-encrypted). Also copy the ZimaOS `data`
folder somewhere safe monthly.

## Security notes

- **Never port-forward 8090** on your router. Access at home on LAN, or
  from outside only via Tailscale (encrypted). The app serves plain
  HTTP, which is fine on LAN/Tailscale but not on the open internet.
- Passwords must be at least 10 characters; 5 wrong logins lock that
  username from that device for 15 minutes.
- Telegram connect codes (member and central) expire in 30 minutes.
