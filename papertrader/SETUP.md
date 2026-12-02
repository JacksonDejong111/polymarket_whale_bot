# Setup — start to finish

Every command is copy-pasteable. Placeholders are written in `CAPITALS` — replace
those and nothing else.

Total time: about 20 minutes, most of it waiting for `pip`.

**What this is:** a paper-trading monitor. It watches 10 wallets, mirrors their
trades into a simulated ledger, and messages you on Telegram. It places no
orders, signs nothing, and holds no keys.

---

## Before you start

You need:

- A VPS running Ubuntu 22.04 / 24.04 or Debian 12 (any $5/month box is plenty —
  this uses well under 200 MB of RAM and almost no CPU)
- SSH access to it
- A Telegram account
- The `papertrader` folder from this project on your local machine

Check your VPS has a new enough Python:

```bash
python3 --version
```

You need **3.9 or newer**. Ubuntu 22.04+ and Debian 12 ship 3.10+, so this is
almost certainly fine. If it says 3.8 or older, install a newer one first:

```bash
sudo apt update && sudo apt install -y python3.11 python3.11-venv
```

and use `python3.11` everywhere below instead of `python3`.

---

## Part 1 — Create the Telegram bot

This is the only part that isn't copy-paste. Takes about 3 minutes.

**1.1 — Make the bot**

1. Open Telegram and search for **@BotFather** (the one with the blue check).
2. Send `/newbot`.
3. It asks for a display name — anything, e.g. `Polymarket Paper`.
4. It asks for a username — must end in `bot`, e.g. `jd_polymarket_paper_bot`.
   If it's taken, try another.
5. It replies with a token that looks like:

   ```
   123456789:ABC-DEF1234ghIkl-zyx57W2v1u123ew11
   ```

   **Copy it.** That's your `TELEGRAM_BOT_TOKEN`.

**1.2 — Get your chat ID**

The bot cannot message you until you message it first — Telegram blocks bots
from starting conversations.

1. In Telegram, search for the bot username you just created.
2. Open it and press **Start** (or send it any message, e.g. `hi`).
3. Now open this URL in a browser, pasting your token in place of `YOUR_TOKEN`:

   ```
   https://api.telegram.org/botYOUR_TOKEN/getUpdates
   ```

4. You'll see JSON. Find `"chat":{"id":123456789,`. That number is your
   `TELEGRAM_CHAT_ID`.

   If you see `{"ok":true,"result":[]}` — an empty result — you haven't actually
   messaged the bot yet. Send it a message and reload.

Keep both values handy for Part 4.

---

## Part 2 — Prepare the VPS

SSH in, then:

```bash
sudo useradd --system --home /opt/papertrader --shell /usr/sbin/nologin papertrader
sudo mkdir -p /opt/papertrader
```

This creates a locked-down service account. The bot runs as this user, not as
root and not as you.

---

## Part 3 — Upload the code

**From your local machine**, in the `polymarket-research` folder.

On Windows, run this in **Git Bash** (not PowerShell) so `scp` is available:

```bash
cd /c/path/to/polymarket-research
tar czf papertrader.tar.gz --exclude=data --exclude=logs --exclude=__pycache__ --exclude=.env papertrader
scp papertrader.tar.gz YOU@YOUR_VPS_IP:/tmp/
```

Then **back on the VPS**:

```bash
cd /tmp && tar xzf papertrader.tar.gz
sudo cp -r /tmp/papertrader/. /opt/papertrader/
sudo mkdir -p /opt/papertrader/data /opt/papertrader/logs
```

> If you'd rather use PowerShell on Windows, `scp` ships with Windows 10+ too —
> just use Windows-style paths: `scp C:\path\to\polymarket-research\papertrader.tar.gz YOU@IP:/tmp/`

---

## Part 4 — Install and configure

Still on the VPS:

```bash
cd /opt/papertrader
sudo python3 -m venv venv
sudo ./venv/bin/pip install --upgrade pip
sudo ./venv/bin/pip install -r requirements.txt
```

Create the config file:

```bash
sudo cp .env.example .env
sudo nano .env
```

Fill in the two Telegram values from Part 1:

```
TELEGRAM_BOT_TOKEN=<your-bot-token>
TELEGRAM_CHAT_ID=123456789
```

Check `REPORT_TZ` matches where you are. It's set to `America/Los_Angeles`
(Pacific). If you're elsewhere, change it — the value must be an IANA name like
`America/New_York`, `Europe/London`, `Asia/Tokyo`.

Save with `Ctrl+O`, `Enter`, then exit with `Ctrl+X`.

Now lock down permissions — the token is a secret:

```bash
sudo chown -R papertrader:papertrader /opt/papertrader
sudo chmod 600 /opt/papertrader/.env
```

---

## Part 5 — Test before enabling anything

**Do not skip this.** A silent bot is worse than no bot, and it's much easier to
debug now than after it's a background service.

**5.1 — Does Telegram work?**

```bash
sudo -u papertrader /opt/papertrader/venv/bin/python /opt/papertrader/bot.py --report
```

A report should appear in Telegram within a couple of seconds. If it doesn't,
stop and fix it — see Troubleshooting below. Everything else depends on this.

**5.2 — Does polling work?**

```bash
sudo -u papertrader /opt/papertrader/venv/bin/python /opt/papertrader/bot.py --once
```

This runs one cycle. You'll see log lines, and you may get a few 🟢 notifications
if any of the 10 wallets traded in the last 6 hours.

> The first run only looks back 6 hours on purpose. Without that it would replay
> months of history and fire hundreds of alerts for trades that already resolved.

**5.3 — Check the state**

```bash
sudo -u papertrader /opt/papertrader/venv/bin/python /opt/papertrader/bot.py --status
```

You should see the wallet count, the entry band, and any open positions.

---

## Part 6 — Install the service

```bash
sudo cp /opt/papertrader/deploy/papertrader.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now papertrader
```

Confirm it's alive:

```bash
sudo systemctl status papertrader
```

You want to see `Active: active (running)`. You should also get a 🤖 "Paper bot
started" message in Telegram.

Watch it work:

```bash
journalctl -u papertrader -f
```

`Ctrl+C` stops watching — it does not stop the bot.

---

## Part 7 — Confirm it survives a reboot

Worth doing once, now, rather than discovering it in a month:

```bash
sudo reboot
```

Wait a minute, SSH back in:

```bash
sudo systemctl status papertrader
```

It should be running again on its own, and you should have a second 🤖 startup
message.

**Setup is done.**

---

## What happens next

- **Within hours:** 🟢 notifications as the followed wallets open positions.
  Some days are busy, some are quiet — the wallets trade when they trade.
- **When a market settles:** 🎉 or 💀 with the P&L and your running total.
- **Every night at 23:00 your time:** 📊 the daily report.
- **After ~61 days:** 🔄 the bot rebalances itself, then ✅ with the new top 10.
  This runs at 04:00 local and takes about 25 minutes.

Give it **at least two weeks** before drawing any conclusion. The strategy's
edge was measured over two-month folds; a handful of days is noise, and a bad
first week means nothing either way.

---

## Day-to-day commands

Run these on the VPS. The long prefix is just "run as the service user with the
right Python":

```bash
P="sudo -u papertrader /opt/papertrader/venv/bin/python /opt/papertrader"

$P/bot.py --status          # ledger state, no notifications
$P/bot.py --report          # send the daily report right now
$P/rebalance.py --dry-run    # see what a rebalance would pick, change nothing
```

Service control:

```bash
sudo systemctl restart papertrader     # after editing .env or wallets.json
sudo systemctl stop papertrader
sudo systemctl start papertrader
journalctl -u papertrader -n 100       # last 100 log lines
journalctl -u papertrader -f           # follow live
```

---

## Tuning

Edit `/opt/papertrader/.env`, then `sudo systemctl restart papertrader`.

| setting | default | what it does |
|---|---|---|
| `PAPER_SCALE` | `0.01` | mirror 1% of each wallet's stake |
| `PAPER_MAX_PER_TRADE` | `250` | never stake more than this on one trade |
| `PAPER_BANKROLL` | `10000` | notional bankroll, used for the return figure |
| `POLL_SECONDS` | `60` | how often to check for new trades |
| `REPORT_HOUR` | `23` | daily report hour, local |
| `NOTIFY_ON_OPEN` | `1` | set `0` to only hear about settled trades |
| `NOTIFY_MIN_STAKE` | `0` | set e.g. `5` to silence tiny positions |
| `AUTO_REBALANCE` | `1` | set `0` to rebalance manually instead |

**If it's too noisy** — the most common first complaint — set
`NOTIFY_MIN_STAKE=5` or `NOTIFY_ON_OPEN=0`. The ledger still records everything;
you just stop hearing about every small entry.

---

## Backups

The only irreplaceable file is the ledger. Back it up weekly:

```bash
sudo crontab -e
```

Add:

```
0 3 * * 0 cp /opt/papertrader/data/paper.db /opt/papertrader/data/paper-backup-$(date +\%Y\%m\%d).db
```

Everything else can be re-uploaded from your machine.

---

## Troubleshooting

**No Telegram message from `--report`**

Check the token and chat ID are on the right lines of `.env` with no quotes and
no trailing spaces. Then test the token directly:

```bash
curl "https://api.telegram.org/botYOUR_TOKEN/getMe"
```

`{"ok":true,...}` means the token is good, so the problem is the chat ID. `{"ok":false}`
means the token is wrong — recheck it with @BotFather.

**`Permission denied` or `unable to open database file`**

Ownership got missed:

```bash
sudo chown -R papertrader:papertrader /opt/papertrader
sudo systemctl restart papertrader
```

**Service won't start**

```bash
journalctl -u papertrader -n 50 --no-pager
```

The error is almost always a typo in `.env` or a missing venv.

**Report arrives at the wrong time**

`REPORT_TZ` must be an IANA name, not an abbreviation. `PST` won't work,
`America/Los_Angeles` will. List valid names:

```bash
timedatectl list-timezones | grep -i america
```

**It's been quiet for a day — is it broken?**

```bash
$P/bot.py --status
```

If `fills recorded` is climbing, it's working and the wallets just haven't traded
in-band. The bot also alerts you if polling fails 10 cycles running, so silence
plus no ⚠️ means it really is a quiet stretch.

**Rebalance failed**

It leaves the existing wallet list untouched and tells you why. The job is
resumable, so just run it again:

```bash
$P/rebalance.py --apply
```

If it keeps failing, `--fresh` discards the partial run and starts over.

---

## A note on what this can and can't tell you

Paper fills assume you got the same price the wallet got. Live, at size, you
wouldn't — your own order moves the book, and you're arriving after theirs
already did. That gap is the single biggest unknown between the backtested
+9% and anything real.

What paper trading *does* tell you, and what makes the next two months worth
spending: how often these wallets actually trade, whether the alerts arrive fast
enough to be actionable, and whether their live results resemble the backtest at
all. Those are the questions worth answering before any money is involved.
