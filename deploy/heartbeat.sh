#!/usr/bin/env bash
# heartbeat.sh — tell an outside monitor that a job just succeeded (a dead-man's switch).
#
#   deploy/heartbeat.sh HEARTBEAT_STOPS_URL
#
# The argument is the NAME of a setting, read from the environment or the fund's .env.
# Its value is that check's ping URL at the monitoring service (for example
# https://hc-ping.com/<uuid>). The monitor alerts when a ping does not arrive on the
# schedule it was given, so silence is the alarm: a Mac that is off, a job that crashed
# and a network that is down all look the same from outside, and all get reported.
#
# Never fails the job it follows: an unset name, a missing .env or an unreachable
# monitor all exit 0. A host without the settings (the Pi, CI, a rehearsal) pings nothing.
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${FUND_DIR:-$SCRIPT_DIR/..}"
NAME="${1:-}"
[ -n "$NAME" ] || exit 0

from_env() {
    [ -f "$REPO_DIR/.env" ] || return 0
    sed -n "s/^$1=//p" "$REPO_DIR/.env" | tail -n1 | sed -e 's/^["'\'']//' -e 's/["'\'']$//'
}

URL="${!NAME:-$(from_env "$NAME")}"
[ -n "$URL" ] || exit 0

curl -fsS -m 10 --retry 3 -o /dev/null "$URL" \
    || echo "[$(date '+%Y-%m-%d %H:%M:%S')] heartbeat $NAME: ping failed"
exit 0
