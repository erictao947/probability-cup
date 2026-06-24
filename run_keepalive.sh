#!/bin/zsh
# Fallback scheduler for the Probability Cup bot.
#
# The launchd job (com.erictao.pcup.daily) is the primary scheduler. This script
# is a SAFETY NET for when launchd is not firing (e.g. its registration was lost
# and it cannot be reloaded without launchctl). It DEFERS to launchd: if launchd
# has spawned a run in the last 35 minutes (its stdout lands in logs/launchd.log,
# which this script never writes to), this tick exits and does nothing, so the
# two schedulers never double-submit. Only when launchd is silent does this run
# the bot.
#
# The API key is read from the launchd plist at runtime and lives only in this
# process's environment. It is never written to disk or logged.
#
# Driven by run_keepalive_loop (a detached `while sleep 1800` loop). To stop the
# loop:  pkill -f run_keepalive.sh ; pkill -f 'probability_cup.*keepalive'

set -u
DIR="/Users/erict/Documents/claude/probability_cup"
PLIST="$HOME/Library/LaunchAgents/com.erictao.pcup.daily.plist"
cd "$DIR" || exit 1

# Defer to launchd if it ran recently.
if find logs/launchd.log -mmin -35 2>/dev/null | grep -q .; then
  echo "$(date '+%Y-%m-%d %H:%M:%S') keepalive: launchd active (<35m), deferring"
  exit 0
fi

KEY=$(plutil -extract EnvironmentVariables.PC_SP_API_KEY raw -o - "$PLIST" 2>/dev/null)
if [ -z "$KEY" ]; then
  echo "$(date '+%Y-%m-%d %H:%M:%S') keepalive: NO KEY in plist — aborting"
  exit 1
fi
echo "$(date '+%Y-%m-%d %H:%M:%S') keepalive: launchd silent — running bot"
PC_SP_API_KEY="$KEY" PC_TIMEZONE="America/Vancouver" \
  "$DIR/.venv/bin/python" main.py --no-email
echo "$(date '+%Y-%m-%d %H:%M:%S') keepalive: run done (exit $?)"
