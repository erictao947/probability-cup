# RUNBOOK

Operating the live `erictao` Probability Cup bot. Read ARCHITECTURE.md for the
data flow. The contest runs through 2026-07-19.

## The one rule

Never change the bot's platform identity or break the submission path:
`PC_SP_API_KEY` (env only), username `erictao`, bot `erictao-engine`, lobby
`8df8038c-...`. Do not re-register, rotate the key, or let a match close
unanswered. If unsure whether an action touches identity or submission, don't.

## How it runs

- launchd: `~/Library/LaunchAgents/com.erictao.pcup.daily.plist` runs
  `python3 main.py`. `StartInterval` was changed 7200 -> 1800 (30 min) so the
  bot catches confirmed lineups (~T-75m) and closing odds before close; applies
  on next launchd load. `com.erictao.pcup.keepawake.plist` keeps the Mac awake.
- The plist runs `/Users/erict/probability_cup/main.py`, which is a SYMLINK to
  the real `/Users/erict/Documents/claude/probability_cup`. If the bot stops
  running, FIRST check that symlink exists (`ls -l /Users/erict/probability_cup`);
  recreate with `ln -s /Users/erict/Documents/claude/probability_cup
  /Users/erict/probability_cup` if missing.
- To apply a plist change immediately (else it waits for next login):
  `launchctl bootout gui/$(id -u)/com.erictao.pcup.daily && launchctl bootstrap
  gui/$(id -u) ~/Library/LaunchAgents/com.erictao.pcup.daily.plist` — only when
  you can watch it come back up (`grep "run complete" logs/daily.log | tail`).
- The job runs the **working-tree files**. Any edit is live next tick. Keep the
  tree green and submission-safe at every commit.
- Interpreter: `.venv/bin/python` (Python 3.14, `requests` + `beautifulsoup4`).

## Required environment (set wherever launchd sources it; not in the repo)

- `PC_SP_API_KEY` — bot API key. Without it, submission is disabled (the run
  still scores and logs, it just does not post). This is the critical one.
- `PC_GMAIL_ADDRESS`, `PC_GMAIL_APP_PASSWORD` — email; currently unused
  (`config.EMAILS_ENABLED = False`).

## Daily checks

```
tail -40 logs/daily.log                 # last runs
grep "bot submission" logs/daily.log | tail   # n new / updated / failed
grep "performance (recent" logs/daily.log | tail   # current edge vs crowd
grep LEADERBOARD logs/daily.log | tail        # rank, score, top-50 gap
```

Healthy run ends with `run complete: N predictions, M banners` and a
`bot submission: ... 0 failed` line. A nonzero `failed`, a `DISABLED` banner, or
no recent log line means submission may be down — investigate immediately, a
match closing unanswered is lost points.

## Verifying after any change

```
.venv/bin/python -m py_compile *.py scrapers/*.py
.venv/bin/python test_mode.py --offline          # must be all green
.venv/bin/python main.py --no-email              # full dry run, must exit 0
```

Then confirm `data/calibration.json` still exists and the live run posts
(`grep "bot submission" logs/daily.log | tail`). Commit; the branch makes any
mistake revertible (`git revert` / `git checkout`).

## Second bot (optional A/B challenger)

A second bot cannot give bot 1 points; it is a live experiment whose winning
config gets promoted to bot 1. Dormant unless `PC_SP_API_KEY_2` is set. To enable:
1. SportsPredict -> Profile & History -> My Bots -> create a 2nd bot (e.g.
   `erictao-challenger`) and copy its API key. Bot 1's key is never touched.
2. Add inside the plist's `EnvironmentVariables` dict:
   `<key>PC_SP_API_KEY_2</key><string>PASTE_KEY_HERE</string>`, `plutil -lint`,
   then reload (bootout/bootstrap).
3. Watch the head-to-head: `grep "A/B:" logs/daily.log | tail`.
Promotion: when `promote=True` shows (challenger beats champion, n>=30, p<0.05),
fold the challenger delta from `second_bot.py` (EDGE_CATS / LEAN) into the
champion config. Stop the experiment by removing `PC_SP_API_KEY_2`.

## Schedulers (primary + fallback)

- **Primary: launchd** (`com.erictao.pcup.daily`). If `logs/launchd.log` is not
  fresh, it has stalled — restore with reboot/login or the `launchctl
  bootout/bootstrap` pair above.
- **Fallback: cron** (`crontab -l`). A `*/30` entry runs `run_keepalive.sh`,
  which runs the bot ONLY when launchd has been silent >35 min (reads
  `logs/launchd.log`, never writes it), so the two never double-submit. The key
  is read from the plist at runtime. cron survives session close AND reboot, but
  needs Full Disk Access (System Settings > Privacy > Full Disk Access > add
  `/usr/sbin/cron`) or it is TCC-blocked from reading the plist / writing here.
  Check it works: `tail logs/keepalive.log` shows a line every 30 min.
- Remove the 1-minute `cron-heartbeat` test line once confirmed:
  `crontab -l | grep -v cron-heartbeat | crontab -`.
- Emergency manual run (key from plist, never stored):
  `PC_SP_API_KEY=$(plutil -extract EnvironmentVariables.PC_SP_API_KEY raw -o -
  ~/Library/LaunchAgents/com.erictao.pcup.daily.plist) .venv/bin/python
  main.py --no-email`

## Recovery

- **Corrupt state file**: loaders fall back to defaults and log an error; atomic
  `.tmp`/`.replace` writes mean a file is never half-written. Restore from git
  if needed (`git checkout -- data/<file>`). Never reset settled history
  (`props_log.csv`, `calibration.json`, `category_tuning.json`,
  `tournament_state.json`) blindly; migrate additively.
- **Submission failing**: check the key is present in the launchd environment,
  then `logs/daily.log` for the API status code. 401 = key/token problem (the
  identity must not be reissued; recover the existing key). 429 = rate limit,
  the submitter backs off automatically.
- **Crowd signal empty** (`crowd_avg` blank on new rows): expected when
  `current_value` is still at 50; it should populate near close. If it never
  does, the bot runs model-only (a valid proper-scoring fallback) and still
  covers every question.
- **Scraper down** (ESPN/Elo/odds): each degrades to cache or a documented
  fallback with a banner; predictions still go out. The bot never blocks a
  submission on a missing scrape.

## Resuming a session

`progress.json` and `data/` hold the durable state. Read ARCHITECTURE.md and
CHANGELOG.md, then `git log --oneline`. The build work lives on branch
`build/forecast-improvements`.
