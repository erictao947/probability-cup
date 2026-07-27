# ⚽ Probability Cup Prediction System

Autonomous forecasting engine for the **Jump Trading Probability Cup** (2026
World Cup, sportspredict.com). It scrapes Elo ratings and betting odds from
public sources, blends them into calibrated probabilities — including Monte
Carlo handling of the 2026 best-third-place group endgames — answers every
open question on the contest platform, submits through the sanctioned bot API,
and re-fits its own weights against settled outcomes. It ran unattended on a
laptop for the full six weeks of the tournament.

## Results

| | |
|---|---|
| Final rank | **216 of 4,013** entrants |
| Peak rank | **103**, at the end of the group stage |
| Forecasts settled | **1,089** across 40 question types and 97 matches |
| Mean Brier | **0.2274** vs crowd **0.2335** (from 2026-06-15, n=943) |
| Platform metric | +1.9 RBP vs crowd; calibration verdict "your confidence matches outcomes" |

Lifetime Brier including the 2026-06-11 to 06-14 cold start is 0.2299 vs a
crowd 0.2328. Every number above is reproducible from `data/props_log.csv` and
`data/leaderboard_history.csv`, both committed here.

> Design: [ARCHITECTURE.md](ARCHITECTURE.md) — the current system, including
> auto-submission and the learning loop.
> Model spec: [STRATEGY.md](STRATEGY.md) · Research: [RESEARCH.md](RESEARCH.md)
> · Adversarial review: [REVIEW.md](REVIEW.md) · Ops: [RUNBOOK.md](RUNBOOK.md)

The operating instructions below describe the original email-based workflow
from the first week. It was later replaced by direct submission through the
platform's bot API (`scrapers/platform_submitter.py`); email is disabled in
`config.py`. The setup steps are otherwise still accurate.

---

## Quick Start (5 minutes)

```bash
cd probability_cup

# 1. Install (a venv avoids this machine's pip3/python3 mismatch)
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 2. Set 3 environment variables (add to ~/.zshrc / ~/.bashrc to persist)
export PC_GMAIL_ADDRESS="you@example.com"
export PC_GMAIL_APP_PASSWORD="xxxx xxxx xxxx xxxx"   # see below
export PC_TIMEZONE="America/New_York"                # your IANA timezone

# 3. Test everything (model math + live scrapers + a real test email)
.venv/bin/python test_mode.py --email

# 4. Check your inbox for "⚽ Probability Cup - TEST EMAIL"
```

**Gmail App Password:** Google Account → Security → enable 2-Step
Verification → search "App passwords" → create one for "Mail". Use that
16-character password, NOT your normal password. Nothing is stored on disk;
credentials live only in environment variables.

Optional: `PC_RECIPIENT` to send predictions to a different address.

---

## Daily operation

```bash
.venv/bin/python main.py
```

One run: settles yesterday's results → refreshes Elo + odds → simulates all
12 groups (10,000 runs, best-third rules) → predicts every match in the next
2 days → validates (sums to 100%, no eliminated teams, ≤12 pp from market)
→ emails you ONE table → logs everything.

- **Idempotent:** run it 50 times, you get one email per day. The email is
  marked sent only after SMTP succeeds, so a failed send retries next run.
  `--force` resends deliberately (e.g. for fresher pre-deadline odds);
  `--no-email` does everything except send.
- **Crash-resilient:** every scraper retries 3× with exponential backoff,
  falls back to alternates (ESPN → Wikipedia; ESPN odds → oddschecker →
  data/manual_odds.csv), then to cached data — with a loud ⚠ banner in the
  email when anything degraded. State files are written atomically.

### Reading the daily email

Each row: match, **deadline in your timezone**, W%/D%/L% (home win / draw /
away win in 90 minutes). Enter these on the platform sliders before the
deadline. Knockout rows also show **"To advance"** numbers — use those if the
platform question says *advances/qualifies*, use W/D/L if it says *wins the
match*. Group-sim advance probabilities and any warnings (dead rubbers,
mutual-draw incentives, source failures) appear below the table.

### Scheduling (run 3×/day so late odds moves are captured)

**Mac (cron):** `crontab -e` and add (one line, absolute paths):

```cron
0 7,12,16 * * * cd /path/to/probability_cup && PC_GMAIL_ADDRESS="you@gmail.com" PC_GMAIL_APP_PASSWORD="xxxx xxxx xxxx xxxx" PC_TIMEZONE="America/New_York" .venv/bin/python main.py >> logs/cron.log 2>&1
```

Only the first run of the day emails; later runs refresh the log and only
email if the morning send failed. Add `--force` to the 16:00 entry if you
want a fresh-odds second email daily.

**Windows (Task Scheduler):** Create Task → Trigger: Daily 7:00 (repeat every
5 hours) → Action: Program `C:\...\probability_cup\.venv\Scripts\python.exe`,
arguments `main.py`, start in the project folder. Set the env vars under
System Properties → Environment Variables.

---

## Keeping Your Laptop Awake 24/7

The keep-awake helper inhibits sleep **only while on AC power** — unplug and
the laptop sleeps normally; replug and inhibition resumes (checked every 60 s,
transitions logged).

```bash
nohup .venv/bin/python keep_awake.py >> logs/keep_awake.log 2>&1 &
```

**Mac — also set once:** System Settings → Battery → Options → *Prevent
automatic sleeping on power adapter when the display is off* → ON, and Lock
Screen → *Turn display off when inactive* is fine to leave on (display can
sleep; the system won't). Shell alternative: `setup_scripts/mac_keep_awake.sh`.
**Verify:** `pmset -g assertions` → look for `PreventUserIdleSystemSleep 1`.

**Windows — also run once as Administrator:**
`setup_scripts\windows_keep_awake.ps1` (zeroes all AC sleep timers; battery
timers untouched). keep_awake.py additionally holds a runtime no-sleep
assertion (no admin needed). **Verify:** `powercfg /requests` shows the
Python process under SYSTEM.

---

## Weekly performance email (Mondays)

- Mean binary Brier for: your submitted blend, market-only, Elo-only, and two
  naive baselines — on real, settled matches.
- Calibration table (predicted vs actual frequency by bucket) with
  over/under-confidence advice.
- Weight optimizer: grid search over realized results; suggests new
  `WEIGHTS` for config.py only when n ≥ 20 matches and improvement ≥ 0.002.
  **Apply suggestions by editing config.py manually** — the system never
  rewrites its own strategy.

## Troubleshooting

| Symptom | Fix |
|---|---|
| No email arrived | `tail logs/daily.log`. SMTP auth error → regenerate the App Password (spaces are OK). Nothing in log → cron env vars missing. |
| "Elo ratings unavailable" banner | eloratings.net down; system uses last snapshot automatically. Persists >2 days → Claude check-in. |
| "no market odds" warnings | ESPN dropped odds; add rows to `data/manual_odds.csv` (`home,away,dec_home,dec_draw,dec_away`) from any odds site. |
| Predictions look wrong for a dead rubber | That's the motivation model (draw boosted). The warning line explains which rule fired. |
| Double emails | Shouldn't happen (sent_log.json). If you forced one, that was `--force`. |
| Laptop slept anyway | Re-run keep_awake.py; verify with `pmset -g assertions` / `powercfg /requests`; check the System Settings item above. |

## Claude check-in schedule (5-minute sessions)

| When | Do |
|---|---|
| **Today (June 11)** | `test_mode.py --email` passes; first real email arrives; keep_awake verified; cron installed. ✔ done in build session |
| **June 27–28 (group stage ends)** | MAJOR: paste latest weekly email to Claude; re-optimize weights for the 2× knockout rounds; **verify on the platform whether knockout questions are 90-min or "advances"**. |
| **Round of 16 (~July 4)** | Quick check: Brier trend, calibration, source health. |
| **Quarterfinals (~July 9)** | If in contention: consider variance strategy for the 3× final. |
| **Before the final (July 19)** | Final review; the final scores 3× — sanity-check by hand. |
| **Ad-hoc triggers** | Weekly Brier rising 2 weeks straight; any source down >2 days; postponement/abandonment chaos; platform changes question formats. |

**Resuming a capped Claude session:** open a new session and paste
*"continue"* — Claude reads `progress.json` (phase, files, next step,
resume prompt) and picks up exactly where it left off.

## Pre-flight checklist

- [ ] `test_mode.py --email` → ALL CHECKS PASSED and test email received
- [ ] Env vars persisted (new terminal: `echo $PC_GMAIL_ADDRESS`)
- [ ] Cron/Task Scheduler entry installed and `logs/cron.log` shows runs
- [ ] keep_awake.py running; assertion verified
- [ ] System Settings / powercfg one-time settings applied
- [ ] You can log into play.sportspredict.com and the deadline times in the
      email match the platform's

## Platform answer sheet (added June 11)

The daily email now leads with **"Your answer sheet"** — every open question
on the platform (10 per match, pulled live from SportsPredict's public API)
with the exact number to enter, the live crowd average next to it, and a
button linking straight to the contest. Question categories and models are in
the STRATEGY.md addendum; per-question logs in `data/props_log.csv`; the
weekly email reports realized Brier vs the crowd (≈ points earned).
⚑-flagged rows (player props, odd combos) are where the model is least
confident — override with your own judgment if you have a view.

## Change highlighting (added June 11)

The system remembers the last number it emailed for every question
(`data/emailed_answers.json`). In each daily email: rows whose number moved
≥2 points are highlighted yellow with "▲ was X — UPDATE THIS"; never-before-
emailed questions get a NEW badge; a banner at the top counts the changes.
Only ONE email per day — the sole exception is an URGENT supplement when a
brand-new question closes before the next daily email would go out.
