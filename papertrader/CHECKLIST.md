# Ordered checklist — CX23 at <server-ip>

Every step in order. Nothing skipped, nothing assumed.

`🔎` = something you need to find and write down
`💻` = run on your **Windows** machine, in **Git Bash**
`🖥️` = run on the **server**, over SSH

Write these three down before you start — every later step uses them:

```
SSH_USER   = ________   (step 1)
BOT_TOKEN  = ________   (step 3)
CHAT_ID    = ________   (step 4)
```

---

## Part A — Find your SSH user

**🔎 1.** Try to log in as `root` (Hetzner's default):

```bash
ssh root@<server-ip>
```

- Logs in → your `SSH_USER` is `root`.
- "Permission denied" → you use a different user. Check your Hetzner console under
  the server's **Rescue** tab, or whatever username you created in June. Try:

```bash
ssh YOUR_USERNAME@<server-ip>
```

**2.** While you are logged in, check there is room for one more service:

```bash
free -h && df -h / && uptime
```

Look for: **available RAM above ~500 MB**, **disk under ~80%**, **load average below ~1.5**.
All three fine → continue. (The bot needs 37 MB, so this is close to a formality.)

**3.** See what is already running, so you know what you are sharing with:

```bash
systemctl list-units --type=service --state=running --no-pager | head -20
```

**4.** Confirm Python is new enough:

```bash
python3 --version
```

Needs **3.9 or newer**. Ubuntu ships 3.10+, so this should pass. If it does not:

```bash
sudo apt update && sudo apt install -y python3.11 python3.11-venv
```

and use `python3.11` instead of `python3` in step 13.

**5.** Log out:

```bash
exit
```

---

## Part B — Create the Telegram bot

**🔎 6.** In Telegram, search **@BotFather** (blue check). Send:

```
/newbot
```

- It asks a display name → type anything, e.g. `Polymarket Paper`
- It asks a username → must end in `bot`, e.g. `jd_polymarket_paper_bot`

**Write down the token it gives you.** Looks like:

```
123456789:ABC-DEF1234ghIkl-zyx57W2v1u123ew11
```

That is your `BOT_TOKEN`.

**7.** Search for the bot you just made, open it, and press **Start**
(or send it `hi`). **The bot cannot message you until you message it first.**

**🔎 8.** Open this in a browser, with your token pasted in:

```
https://api.telegram.org/botBOT_TOKEN/getUpdates
```

Find `"chat":{"id":123456789,` — that number is your `CHAT_ID`.

> Seeing `{"ok":true,"result":[]}`? You skipped step 7. Message the bot, reload.

---

## Part C — Upload the code

**💻 9.** Package it:

```bash
cd /c/path/to/polymarket-research
tar czf papertrader.tar.gz --exclude=data --exclude=logs --exclude=__pycache__ --exclude=.env papertrader
```

**💻 10.** Send it up (substitute your `SSH_USER`):

```bash
scp papertrader.tar.gz SSH_USER@<server-ip>:/tmp/
```

**💻 11.** Log in:

```bash
ssh SSH_USER@<server-ip>
```

Everything from here is on the server.

---

## Part D — Install

**🖥️ 12.** Create the service account and unpack:

```bash
sudo useradd --system --home /opt/papertrader --shell /usr/sbin/nologin papertrader
sudo mkdir -p /opt/papertrader
cd /tmp && tar xzf papertrader.tar.gz
sudo cp -r /tmp/papertrader/. /opt/papertrader/
sudo mkdir -p /opt/papertrader/data /opt/papertrader/logs
```

**🖥️ 13.** Build the virtualenv:

```bash
cd /opt/papertrader
sudo python3 -m venv venv
sudo ./venv/bin/pip install --upgrade pip
sudo ./venv/bin/pip install -r requirements.txt
```

---

## Part E — Configure

**🖥️ 14.** Create the config file:

```bash
sudo cp /opt/papertrader/.env.example /opt/papertrader/.env
sudo nano /opt/papertrader/.env
```

**15.** Fill in your two values from Part B:

```
TELEGRAM_BOT_TOKEN=<your-bot-token>
TELEGRAM_CHAT_ID=123456789
```

No quotes, no spaces around the `=`.

Check `REPORT_TZ=America/Los_Angeles` matches where you are. If not, use an IANA
name — `America/New_York`, `Europe/London`. Not `PST`, that will not work.

Save: `Ctrl+O`, `Enter`, then `Ctrl+X`.

**🖥️ 16.** Lock down permissions (the token is a secret):

```bash
sudo chown -R papertrader:papertrader /opt/papertrader
sudo chmod 600 /opt/papertrader/.env
```

---

## Part F — Test before enabling anything

**🖥️ 17.** Prove Telegram works:

```bash
sudo -u papertrader /opt/papertrader/venv/bin/python /opt/papertrader/bot.py --report
```

**A report must appear in Telegram within a few seconds.**
If it does not, stop here and go to Troubleshooting. Everything else depends on
this one link working.

**🖥️ 18.** Prove polling works:

```bash
sudo -u papertrader /opt/papertrader/venv/bin/python /opt/papertrader/bot.py --once
```

You will see log lines, and possibly a few 🟢 alerts if any of the 10 wallets
traded in the last 6 hours. Zero alerts is also a valid result — it means they
have not traded in-band recently.

**🖥️ 19.** Check the ledger state:

```bash
sudo -u papertrader /opt/papertrader/venv/bin/python /opt/papertrader/bot.py --status
```

You should see 10 wallets, the entry band `0.3-0.9`, and
`telegram configured : True`.

---

## Part G — Turn it on

**🖥️ 20.** Install and start the service:

```bash
sudo cp /opt/papertrader/deploy/papertrader.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now papertrader
```

**🖥️ 21.** Confirm it is running:

```bash
sudo systemctl status papertrader
```

Want to see `Active: active (running)`. You should also get a 🤖 **Paper bot
started** message in Telegram.

**🖥️ 22.** Watch it for a minute:

```bash
journalctl -u papertrader -f
```

`Ctrl+C` stops watching. It does **not** stop the bot.

---

## Part H — Prove it survives a reboot

**🖥️ 23.** Reboot:

```bash
sudo reboot
```

**24.** Wait ~60 seconds, log back in, and check:

```bash
ssh SSH_USER@<server-ip>
sudo systemctl status papertrader
```

Running again on its own + a second 🤖 startup message = **done.**

---

## Part I — Weekly ledger backup (optional, 1 minute)

**🖥️ 25.**

```bash
sudo crontab -e
```

Add this line at the bottom:

```
0 3 * * 0 cp /opt/papertrader/data/paper.db /opt/papertrader/data/paper-backup-$(date +\%Y\%m\%d).db
```

Save and exit. `paper.db` is the only irreplaceable file; everything else can be
re-uploaded.

---

## Commands you will actually use afterwards

Set the shortcut once per SSH session:

```bash
P="sudo -u papertrader /opt/papertrader/venv/bin/python /opt/papertrader"
```

Then:

```bash
$P/bot.py --status            # ledger state
$P/bot.py --report            # send the daily report now
$P/rebalance.py --dry-run     # preview a rebalance, change nothing

sudo systemctl restart papertrader    # after editing .env
journalctl -u papertrader -n 100      # last 100 log lines
journalctl -u papertrader -f          # follow live
```

---

## Troubleshooting

**Step 17 produced no Telegram message**

Test the token on its own:

```bash
curl "https://api.telegram.org/botBOT_TOKEN/getMe"
```

- `{"ok":true,...}` → token is good, so the `CHAT_ID` is wrong. Redo step 8.
- `{"ok":false,...}` → token is wrong. Recheck it with @BotFather.

Also confirm `.env` has no quotes and no trailing spaces:

```bash
sudo cat -A /opt/papertrader/.env | grep TELEGRAM
```

Lines should end in `$` with nothing between it and the value.

**`Permission denied` / `unable to open database file`**

Step 16 was missed or run too early:

```bash
sudo chown -R papertrader:papertrader /opt/papertrader
sudo systemctl restart papertrader
```

**Service will not start**

```bash
journalctl -u papertrader -n 50 --no-pager
```

Almost always a typo in `.env` or a missing venv.

**Report arrives at the wrong hour**

`REPORT_TZ` must be an IANA name. Find yours:

```bash
timedatectl list-timezones | grep -i YOUR_REGION
```

**Quiet for a day — broken or just quiet?**

```bash
$P/bot.py --status
```

If `fills recorded` is climbing, it is working and the wallets simply have not
traded in-band. The bot alerts you after 10 consecutive polling failures, so
silence with no ⚠️ means a genuinely quiet stretch.

**Too many notifications**

Edit `.env`, then restart:

```
NOTIFY_MIN_STAKE=5      # ignore small positions
NOTIFY_ON_OPEN=0        # only hear about settled trades and the daily report
```

The ledger still records everything either way.
