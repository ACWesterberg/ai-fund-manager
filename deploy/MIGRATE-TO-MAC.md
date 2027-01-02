# Moving the fund manager from the Pi to the Mac Studio

The Mac becomes the fund's only host. ai-studio runs the machine (the gateway, the
dashboard); this repo brings its own launchd jobs (ai-studio ADR 0010). **The Pi has no
role afterwards** (owner, 2026-12-21): no watchdog, no fallback, nothing left running on
it. What watched the Mac from the Pi is replaced by an outside monitor that the Mac pings
(`deploy/heartbeat.sh`, step 0.8).

Decisions this runbook follows (owner, 2026-12-21):

- **The Mac is always awake.** No awake windows are set for the fund.
- **DeepSwing is retired with the Pi**, and `trade.westerberg.dev` with it.
- **Automatic login, FileVault off**, so the jobs come back by themselves after a restart.
- **No Cloudflare Access** in front of `fund.westerberg.dev`; the app's own login is the gate.
- **`paper-review --all` stays off** (it never ran on the Pi). `paper-watch` does run
  (owner, 2027-01-02): it was on by hand on the Pi, and is now in `deploy/managed_cron.sh`.

## What has to come across, and why all at once

Everything git does not hold is state, and most of it exists only on the Pi:

| State | Where | Replaceable? |
| --- | --- | --- |
| The five fund ledgers, NAV, recommendations, outcomes, learnings | `data/fund*.db` | **No** |
| Live and paper sleeves (real broker mirrors among them) | `data/paper/*.db` | **No**, and missing from the old daily backup |
| Active guidance, inactive candidates, search checkpoints, batch ids, request cache | `config/compiled/` (not in git) | **No** (paid for) |
| Shadow comparisons (immutable, scored later) | `data/shadow/` | **No** |
| What-If results, ticker aliases, reports, logs | `data/whatif/`, `data/ticker_aliases.json`, `data/reports*/`, `data/logs/` | Mostly no |
| Run archive: what each run could see (every screened name, raw fundamentals) | `data/archive/` | **No** |
| API keys, Telegram, dashboard password, session key | `.env`, `data/web/session.key` | Re-enterable |
| Montrose OAuth token, instrument map | `data/montrose/` | Token: BankID login again; map: rebuilt by hand |
| FinanceData cache (prices, fundamentals, news, universe change history) | `~/.financedata/cache.db`, or wherever `FINANCEDATA_DB` points | Prices yes; aged-off news and the universe history no |

On 2026-12-20 the Pi held 6.4 GB in `data/`, of which 5.2 GB is `data/backups/` (old
archives, which the export skips), plus 694 MB of FinanceData cache at the default path.
The Pi had 71 GB free, so the export fits.

### FinanceData comes too, as code and as a cache

FinanceData has no state in its own checkout, only code and a committed universe
snapshot. On the Mac it is a fresh clone beside the fund (step 0.6). Its state is one
SQLite cache, which the export carries: `~/.financedata/` by default, or the file
`FINANCEDATA_DB` names (in the environment or the fund's `.env`; `export` refuses if that
is outside the home directory rather than leave it behind). If that path is not the
default, set `FINANCEDATA_DB` in the Mac's `.env` to its new location.

The move copies the cache and removes nothing from the Pi. DeepSwing, the other user of
that cache, is retired with the Pi and is not moved.

The funds cannot be split across machines: each fund's optimizer pools training
examples from the other four databases (`optimizer.pool_configs`), and one Telegram bot
and one dashboard serve all five. So the real book moves in the same cutover as the
sims, and the outside monitor has to be set up first (step 0.8).

`deploy/migrate.py` moves all of the above in one archive. It finds the state by asking
git what it does not track rather than from a list, snapshots every SQLite file through
the online backup API, and writes a manifest with each file's hash and each database's
row counts and integrity check. `restore` refuses to finish unless every file matches the
manifest, and never overwrites a differing file without `--force`.

## 0. The Mac, once

ai-studio must already be running there (its `docs/day-one.md`), then:

1. **Time zone** Europe/Stockholm, since every job time is local:
   `sudo systemsetup -settimezone Europe/Stockholm`
2. **Never sleep, and start again after a power cut:**
   ```bash
   sudo pmset -a sleep 0 disksleep 0 autorestart 1
   pmset -g | grep -E ' sleep|disksleep|autorestart'    # check
   ```
   Leave `power.enabled: false` in ai-studio's `config/ai-studio.yaml`: the fund needs no
   awake windows. Every job still runs under `studio power run` (`launchd.py` wraps them
   all in it), which does no harm on a Mac that never sleeps. Turn off automatic
   installation of macOS updates, so a restart happens when you choose.

   Check that the finance window under `gpu.reserve` in that file is on.
3. **Log in automatically** at boot (System Settings → Users & Groups). The jobs are
   LaunchAgents, like ai-studio's own, and only start in a logged-in session. Automatic
   login needs FileVault off; the disk then holds `.env` and the Montrose token without a
   password in front of them (accepted by the owner).
4. **Tools**: `brew install tesseract tesseract-lang rclone`, and uv
   (`curl -LsSf https://astral.sh/uv/install.sh | sh`).
5. **rclone**: copy `~/.config/rclone/rclone.conf` from the Pi, then `rclone lsd gdrive:`.
6. **GitHub SSH key** (`deploy/SETUP.md` §2), then clone both repos side by side in the
   home folder and install. This is the live checkout: only `deploy.sh` writes to it. Keep
   it apart from the working copies in `~/Developer`, where branches change under it.
   ```bash
   cd ~ && git clone git@github.com:acwesterberg/ai-fund-manager.git
   git clone git@github.com:acwesterberg/FinanceData.git
   ln -s ~/Developer/ai-studio ~/ai-studio     # launchd.py and deploy.sh look for studio here
   cd ai-fund-manager && git checkout deploy
   uv venv .venv && uv pip install -e ../FinanceData && uv pip install -e .
   ```
   `launchd.py` finds ai-studio's `studio` CLI at `../ai-studio` or `~/ai-studio`, and
   `deploy.sh` calls it with no flag on every deploy, hence the link. FinanceData stays on
   `main` (`deploy.sh` checks that on every deploy), which is why it is its own clone.
7. **FinanceData's API keys.** On 2026-12-20 the Pi's fund `.env` held
   `ALPHA_VANTAGE_API_KEY`, `NEWS_API_KEY`, `FINNHUB_API_KEY` and `FRED_API_KEY`, so the
   archive carries them. No EODHD token was set there. To check for keys kept elsewhere
   on the Pi:
   ```bash
   grep -lE 'EODHD|ALPHA_VANTAGE|NEWS_API|FINNHUB|FRED' ~/Documents/ai-fund-manager/.env ~/.bashrc ~/.profile /etc/systemd/system/*.service 2>/dev/null
   ```
8. **The outside monitor.** At a service that alerts when an expected HTTP ping does not
   arrive (Healthchecks.io is the one planned), make three checks, each alerting to
   Telegram, and keep their ping URLs for the cutover:

   | Setting in `.env` | Pinged by | Schedule to give the monitor | Grace |
   | --- | --- | --- | --- |
   | `HEARTBEAT_ALIVE_URL` | its own job, every 15 min, day and night | every 15 minutes | 15 min |
   | `HEARTBEAT_STOPS_URL` | `fund check-stops`, when it exits 0 | `*/15 9-17 * * 1-5`, Europe/Stockholm | 20 min |
   | `HEARTBEAT_BACKUP_URL` | `deploy/backup.sh`, when it exits 0 | `0 3 * * *`, Europe/Stockholm | 2 hours |

   Silence is the alarm, so a Mac that is off, a job that crashed and a home network that
   is down are all reported, from outside the house. What the stops ping proves is that
   `check-stops` ran to the end without failing. It does not prove every price was fresh:
   the command catches some fetch errors and still exits 0.

   `deploy/heartbeat.sh` does nothing while a setting is missing, so nothing is pinged
   until the URLs are in the Mac's `.env` (step 2).

## 1. Rehearse (the Pi keeps running)

On the Pi:
```bash
cd ~/Documents/ai-fund-manager && python3 deploy/migrate.py export --live
scp ~/fund-migration-*.tgz mac-studio:
```
On the Mac:
```bash
cd ~/ai-fund-manager && python3 deploy/migrate.py restore ~/fund-migration-*.tgz
.venv/bin/fund status
FUND_CONFIG=config/config_global.yaml .venv/bin/fund status
.venv/bin/fund run --dry-run --skip-news
.venv/bin/uvicorn fundmgr.web.app:app --port 8010    # look, then Ctrl-C
python3 deploy/macos/launchd.py plan
```
During the rehearsal, **do not start the bot or install the jobs on the Mac.** Two bots
on one Telegram token fight over updates, and two sets of jobs would fill the
simulations twice. Also **run no Montrose or account command on the Mac**
(`montrose-*`, `account-sync`, `report-check`, `earnings-watch`) until cutover. The
archive carries the Montrose OAuth token (`data/montrose/token.json`). If the Mac uses its
refresh token, the Pi's copy can stop working and need a fresh BankID login.

**Try launchd with the one job that touches nothing.** The steps above never run a job
under launchd or `studio power run`, and that is how every job runs after the cutover.
Put only `HEARTBEAT_ALIVE_URL` in the Mac's `.env`, then:
```bash
python3 deploy/macos/launchd.py install --dry-run       # writes every plist, loads none
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.fundmgr.heartbeat.plist
launchctl kickstart gui/$(id -u)/com.fundmgr.heartbeat   # run it now
tail -3 data/logs/launchd.log; ls -l data/logs/heartbeat.log   # and the monitor shows a ping
python3 deploy/macos/launchd.py uninstall                # removes ALL the plists again
```
**Do not skip the last line.** launchd loads every plist in `~/Library/LaunchAgents` at
the next login, so plists left behind would start the bot and every job on the Mac at the
next restart, beside the Pi's. Take `HEARTBEAT_ALIVE_URL` out of `.env` again afterwards
(the cutover restore replaces `.env` anyway).

Also restore one archive from Google Drive into a scratch folder
(`python3 deploy/migrate.py restore <archive>` from a second clone): after the cutover
the backups are the only way back (see Rolling back).

## 2. Cut over

Choose a Saturday: no market, and nothing with a model call runs until Sunday. Sunday's
optimize checks (from 02:00) and `account-plan` (18:11) are then the first jobs on the
Mac, a day before the Monday runs and the first `check-stops` on the real book.

First point deploys at the Mac (**Deploys** below), so that no deploy reaches the Pi
after this point. Then, on the Pi, stop everything that writes. **Do not use
`crontab -r`**: `pi-crontab.sh strip` removes only the fund's lines and the
`managed_cron.sh` block, and saves the whole table first.
```bash
cd ~/Documents/ai-fund-manager
deploy/pi-crontab.sh strip      # → ~/crontab.before-mac, then the fund's lines removed
crontab -l                      # check: no fund line left
pgrep -af fund        # wait until nothing but the services is left
sudo systemctl disable --now fundmgr-bot fundmgr-web fundmgr-global-web
cd ~/Documents/ai-fund-manager && python3 deploy/migrate.py export
scp ~/fund-migration-*.tgz mac-studio:
```
`export` refuses while a fund process or a crontab line that mentions the repo is still
there. That is deliberate: anything written after the snapshot would stay on the Pi.

On the Mac:
```bash
cd ~/ai-fund-manager
python3 deploy/migrate.py restore ~/fund-migration-<final>.tgz --force   # --force only over a rehearsal
# add HEARTBEAT_ALIVE_URL, HEARTBEAT_STOPS_URL and HEARTBEAT_BACKUP_URL to .env (step 0.8)
python3 deploy/macos/launchd.py install
python3 deploy/migrate.py verify
```
The fund's `tested-revision` came across in the archive, so the Mac will deploy only what
CI last passed. To deploy the current `deploy` head by hand:
`EXPECTED_REVISION=$(git rev-parse origin/deploy) deploy/deploy.sh`.

**The public address.** `fund.westerberg.dev` is a public hostname on a Cloudflare tunnel,
set in the Cloudflare dashboard (Zero Trust → Networks → Tunnels); it is not in the Pi's
local `cloudflared` config. Note beforehand which tunnel carries it and where it points.
Now move that hostname to the Mac's tunnel (the one that serves `studio.` and
`ai.westerberg.dev`), service `http://localhost:8010`, and do the same for the sims on
8011 if they have a hostname. Expect a minute or two when the address does not answer.

Then check, in this order:
- `launchctl list | grep fundmgr` lists the jobs
- `/status` answers in Telegram
- the dashboard loads at `https://fund.westerberg.dev` and you can log in (sims under `/sim*`)
- the monitor shows a first `alive` ping within 15 minutes
- `.venv/bin/fund montrose-reconcile` works; if Montrose asks, log in again with BankID
  (`fund montrose-login`)

Delete the archives once restored: they contain `.env`.

**Deploys.** `deploy.sh` goes live only with a revision GitHub Actions has recorded as
tested, and Actions records it by calling `deploy.sh` on the host over SSH. The 5-minute
poll (`poll-deploy.sh`) cannot deploy a new revision by itself; it only retries one
Actions already recorded. So the SSH deploy stays: in GitHub → Settings → Secrets, point
`PI_TAILSCALE_IP`, `PI_SSH_USER` and `PI_SSH_KEY` at the Mac, and add
`FUND_DIR=/Users/<you>/ai-fund-manager`. Remote Login on the Mac is already set up by
ai-studio (`scripts/setup-ssh.sh`: keys only, your account only); add the deploy key to
`~/.ssh/authorized_keys`. That key can run anything as your user on your home computer.
Use a key made for this alone, and consider limiting it to `deploy.sh` with a
`command="…"` entry in `authorized_keys` (not done yet). `deploy.sh` detects macOS,
restarts the launchd agents, and regenerates the launchd jobs from `cron.example` plus the
`managed_cron.sh` block (reloading only those that changed). A Mac never gets the managed
jobs in cron.

On the Pi, mark the checkout as retired and park the old data where nothing will use it
by accident:
```bash
cd ~/Documents/ai-fund-manager
mv data data.moved-to-mac-$(date +%Y%m%d) && mkdir -p data/logs
echo "$(date +%F), mac-studio" > data/moved-to-mac   # deploy.sh now refuses to run here
```
Do **not** run `deploy/pi-crontab.sh watchdog`: the Pi does not watch the Mac.

## 3. What changes in day-to-day running

- **The Mac is always on**, so the bot and the dashboard answer day and night, and every
  job runs at its own time.
- **A restart is the one gap.** Jobs come back at the automatic login. A calendar job
  whose time passed while the Mac was off is not caught up by launchd; the next one runs
  on schedule. The `alive` check reports an outage longer than about half an hour.
- **Backups** stay this repo's own (`deploy/backup.sh` → Google Drive). It takes the same
  export as the migration, so live sleeves, compiled guidance and shadow comparisons are
  included, and the run archive syncs to its own never-pruned remote. The Mac uses the
  same remotes with the copied `rclone.conf`. By default a backup leaves out `.env` and
  the Montrose token (`BACKUP_ENV=0`). ai-studio's `pg_dumpall` does not cover SQLite.
- **Alerts about the Mac come from the monitor**, not from the fund's bot: no `alive`
  ping for half an hour, no successful `check-stops` in trading hours, or no backup. A
  stops alert means: look at your positions in Montrose.
- **IBKR live prices become possible** once the fund is here, since IB Gateway runs on
  this Mac. Planned on the branch `docs/ibkr-prices-roadmap`.

## Rolling back

In the first weeks the Pi's parked `data.moved-to-mac-*` folder is a cold copy, but it
stops at the cutover. The way back that keeps what happened since is on the Mac:

1. `python3 deploy/macos/launchd.py uninstall` (stops the bot, the dashboards and every job).
2. `python3 deploy/migrate.py export` for a snapshot of the state as it is.
3. Restore the last good archive, either that one or one from Google Drive:
   `python3 deploy/migrate.py restore <archive> --force`. A backup has no `.env` or
   Montrose token; the ones on the Mac stay in place.
4. `python3 deploy/macos/launchd.py install`.

To go back to the Pi while it still exists: take the export in step 2, restore it on the
Pi (`--force`), put the crontab back with `deploy/pi-crontab.sh restore`, remove
`data/moved-to-mac`, run `sudo systemctl enable --now fundmgr-bot fundmgr-web
fundmgr-global-web`, and move `fund.westerberg.dev` back to the Pi's tunnel.

## Retiring the Pi

After a few weeks without needing it: take a last archive of DeepSwing's data if you want
to keep it, remove `trade.westerberg.dev` and the Pi's tunnel in Cloudflare, remove the Pi
from Tailscale, and wipe the card. `deploy/watchdog.sh`, `deploy/cron.pi-watchdog` and
the `watchdog` command of `pi-crontab.sh` are no longer used and can be deleted with
their tests in a later change.
