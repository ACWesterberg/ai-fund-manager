#!/usr/bin/env bash
# managed_cron.sh — keep the deploy-managed cron jobs in the Pi's crontab.
# Called by deploy.sh. Everything else in the crontab is hand-maintained from
# deploy/cron.example and is never touched: only the lines between the two
# markers below are rewritten, so re-running is a no-op and editing a job here
# and deploying is how it changes. Advisory — a failure here never fails a deploy.
#
# `managed_cron.sh --print [repo]` prints the block and touches nothing: the Mac turns
# it into launchd jobs (deploy/macos/launchd.py) instead of installing it in cron.
set -uo pipefail

PRINT=0
[ "${1:-}" = "--print" ] && { PRINT=1; shift; }
REPO_DIR="$(cd "${1:-$(dirname "${BASH_SOURCE[0]}")/..}" && pwd)"
BEGIN="# >>> fundmgr managed (deploy/managed_cron.sh) — edit there, not here >>>"
END="# <<< fundmgr managed <<<"

block() {
    cat <<CRON
$BEGIN
# Broker accounts (/accounts): read every Montrose-linked account each 30 min in
# trading hours and book what changed. Read-only; an LLM call only for a newly
# bought name; Telegram only on a change.
*/30 9-22 * * 1-5 cd $REPO_DIR && .venv/bin/fund account-sync --all >> data/logs/accounts.log 2>&1
# Refresh every account holding's hold/add/trim/exit view on Sunday evening, to
# be read before the week starts. It was Saturday 08:41 until 2026-12-19: two
# days of news then sat between the plan and the first chance to act on it.
11 18 * * 0 cd $REPO_DIR && .venv/bin/fund account-plan >> data/logs/accounts.log 2>&1
# The tickets for that plan's trades, once each market has opened: a price and
# news check, then the ticket or the reason it is held back. Quiet and free
# when nothing is waiting. Off the half hours, where account-sync runs.
5-59/10 9-17 * * 1-5 cd $REPO_DIR && .venv/bin/fund account-tickets >> data/logs/accounts.log 2>&1
# Held positions' reports (real fund). Evening before: a heads-up with the thesis
# (earnings-watch, no model). Once out: report-check reads it against the thesis
# — 08:45 lands before the 09:00 open for the usual 07:30 Nordic release; 18:30
# catches midday reports. Advisory; never trades.
30 18 * * 1-5 cd $REPO_DIR && .venv/bin/fund earnings-watch >> data/logs/earnings_watch.log 2>&1
45 8 * * 1-5 cd $REPO_DIR && .venv/bin/fund report-check >> data/logs/report_check.log 2>&1
30 18 * * 1-5 cd $REPO_DIR && .venv/bin/fund report-check >> data/logs/report_check.log 2>&1
# Montrose trades → the real fund's ledger, every 30 min in trading hours: books
# the account's own transactions (montrose.auto_book) and says what it booked.
*/30 9-21 * * 1-5 cd $REPO_DIR && .venv/bin/fund montrose-import --auto --notify >> data/logs/montrose.log 2>&1
# Rules-only paper book (engine/rules_book.py): the formula the model is measured
# against. Checked every weekday morning once the Nordic venues are open; it only
# acts when the book is missing or its quarter is up. No model calls.
15 10 * * 1-5 cd $REPO_DIR && .venv/bin/fund rules-book --if-due --notify >> data/logs/rules_book.log 2>&1
# The real fund's value, once a day after Stockholm has closed. Runs and fills were
# the only things that stored it (1-4 days a week), so its chart had gaps the
# accounts and the rules-only book do not have. 17:55 and not at the 17:30 close:
# Yahoo's Nordic quotes are 15 minutes late. No model calls, no trades.
55 17 * * 1-5 cd $REPO_DIR && .venv/bin/fund mark --if-trading-day >> data/logs/mark.log 2>&1
# Sell limits and horizons of the accounts, hourly in the afternoon and through the
# US session, at live prices. paper-track checks them too, but at 22:15, when every
# market they trade on has closed. Alerts only when a limit is newly crossed; no model
# calls. It ran on the Pi as a hand-written line, so the move to the Mac lost it.
30 15-21 * * 1-5 cd $REPO_DIR && .venv/bin/fund paper-watch >> data/logs/paper_watch.log 2>&1
# The stock list, from Yahoo's screener: adds new listings, switches off what has stopped
# trading, and says what changed on Telegram. Before shortlist-warm, which reads the
# list, and well before the Monday run. No model calls.
11 17 * * 0 cd $REPO_DIR && .venv/bin/fund refresh-universe --notify >> data/logs/universe.log 2>&1
# F-scores for the rules_shortlist shadow arm, fetched at a quiet time: inside
# the Monday run Yahoo has just served 1,605 price histories and refuses the
# statements. Cached a month, so later runs fetch only names new to the list.
40 18 * * 0,3 cd $REPO_DIR && .venv/bin/fund shortlist-warm >> data/logs/shortlist_warm.log 2>&1
$END
CRON
}

[ "$PRINT" = 1 ] && { block; exit 0; }

current="$(crontab -l 2>/dev/null || true)"
# Drop any previous managed block, keep every other line exactly as it was.
rest="$(printf '%s\n' "$current" | awk -v b="$BEGIN" -v e="$END" '
    $0 == b {skip = 1; next}
    $0 == e {skip = 0; next}
    !skip')"
# A job already added by hand outside the block would run twice — say so, and
# leave it to the operator rather than guess which copy to keep.
if printf '%s\n' "$rest" | grep -v '^[[:space:]]*#' | grep -qE 'fund (account-(sync --all|plan|tickets)|earnings-watch|report-check|montrose-import --auto|rules-book|mark|paper-watch|refresh-universe|shortlist-warm)'; then
    echo "managed_cron: managed jobs already in the crontab outside the managed block — not adding them again"
    exit 0
fi
wanted="$(printf '%s\n%s\n' "${rest%$'\n'}" "$(block)" | sed '/./,$!d')"
if [ "$wanted" = "$current" ]; then
    echo "managed_cron: crontab already up to date"
    exit 0
fi
printf '%s\n' "$wanted" | crontab - && echo "managed_cron: crontab updated"
