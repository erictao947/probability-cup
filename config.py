"""Central configuration for the Probability Cup system.

Secrets come from environment variables only — never hardcode credentials.
Required:
    PC_GMAIL_ADDRESS      Gmail address used to SEND mail
    PC_GMAIL_APP_PASSWORD Gmail App Password (Google Account > Security >
                          2-Step Verification > App passwords)
Optional:
    PC_RECIPIENT          Where to send predictions (default: PC_GMAIL_ADDRESS)
    PC_TIMEZONE           IANA timezone for deadlines (default: system local)
"""

import os
from pathlib import Path

# ---------------------------------------------------------------- paths
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
CACHE_DIR = DATA_DIR / "cache"
LOG_DIR = BASE_DIR / "logs"
for _d in (DATA_DIR, CACHE_DIR, LOG_DIR):
    _d.mkdir(parents=True, exist_ok=True)

PREDICTIONS_LOG = DATA_DIR / "predictions_log.csv"   # every prediction + outcome
SENT_LOG = DATA_DIR / "sent_log.json"                # idempotency ledger
ELO_HISTORY = DATA_DIR / "elo_history.json"          # daily Elo snapshots (form)
STATE_FILE = DATA_DIR / "tournament_state.json"      # standings, eliminations
MANUAL_ODDS = DATA_DIR / "manual_odds.csv"           # last-resort odds fallback
PROPS_LOG = DATA_DIR / "props_log.csv"               # platform question log

PLATFORM_URL = ("https://play.sportspredict.com/probability-events/"
                "aa5572ec-5930-4d99-b06b-f8966333d172/home")

# ---------------------------------------------------------------- email
GMAIL_ADDRESS = os.environ.get("PC_GMAIL_ADDRESS", "")
GMAIL_APP_PASSWORD = os.environ.get("PC_GMAIL_APP_PASSWORD", "")
RECIPIENT = os.environ.get("PC_RECIPIENT", GMAIL_ADDRESS)
SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465  # SSL

# ---------------------------------------------------------------- timezone
# IANA name, e.g. "America/New_York". Empty = system local timezone.
TIMEZONE = os.environ.get("PC_TIMEZONE", "")

# ---------------------------------------------------------------- model
# Blend weights (must sum to 1). See STRATEGY.md before changing.
WEIGHTS = {
    "market": 0.60,
    "elo": 0.30,
    "form": 0.10,
}

# ---------------------------------------------------------------- AGGRESSIVE
# Variance-seeking mode (Jul 2, authorized): to have any shot at top-50 from
# rank ~184, a calibrated crowd-tracker is hopeless — it finishes mid-pack with
# near-certainty. Aggressive mode sharpens confident answers toward the extremes
# (higher variance, small expected-Brier cost) so the tail outcome (top-50)
# becomes possible. This DELIBERATELY breaks the "honest probabilities" invariant
# for RANK, at Eric's explicit direction. Bot 1 runs aggressive (the moon-shot);
# bot 2 un-sharpens back to disciplined (the floor/hedge).
#   p -> 0.5 + SHARPEN_K * (p - 0.5), then clip. Calibration (which shrinks) is
#   bypassed in aggressive mode so it can't neutralize the sharpening.
# REVERTED Jul 4: aggressive mode scored WORSE on live settled data (bot1 0.2289
# vs disciplined bot2 0.2252) with 13 confident-and-wrong penalties, while rank
# fell 184->282. The variance gamble failed. Back to disciplined (calibrated),
# the config that kept pace with the top-50 cutoff.
AGGRESSIVE = False
SHARPEN_K = 1.6                 # >1 = more confident/volatile; 1.0 = disciplined

ELO_HOME_ADVANTAGE = 100        # hosts playing in their own country
HOST_COUNTRIES = {"United States", "Mexico", "Canada"}

DRAW_BASE = 0.30                # p_draw at perfectly even matchup
DRAW_SLOPE = 0.40               # decay vs |2*p_raw - 1|
DRAW_MIN = 0.08
DRAW_MAX = 0.30

FORM_ELO_MULT = 0.5             # form delta added to elo diff (STRATEGY step 3)
FORM_CLIP = 60                  # max |30-day elo delta| considered
FORM_WINDOW_DAYS = 30

SHOOTOUT_ELO_DIVISOR = 600      # penalties compress skill differences

PROB_FLOOR = 0.02               # never submit below 2% / above 98%
PROB_CEIL = 0.98
MARKET_GUARD_PP = 0.12          # max deviation from vig-free market

# Group endgame Monte Carlo
N_SIMULATIONS = 10000
TOTAL_GOALS_LAMBDA = 2.6
DEAD_RUBBER_DRAW_BOOST = 0.06
MUTUAL_DRAW_BOOST = 0.08
NEEDY_TEAM_BOOST = 0.04

# ---------------------------------------------------------------- scraping
USER_AGENT = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
              "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36")
REQUEST_TIMEOUT = 25
MAX_RETRIES = 3
BACKOFF_BASE = 2.0              # seconds; exponential: 2, 4, 8
CACHE_TTL_HOURS = 6
ELO_STALE_DAYS = 7              # warn if Elo data older than this

ESPN_SCOREBOARD = ("https://site.api.espn.com/apis/site/v2/sports/soccer/"
                   "fifa.world/scoreboard")
ELO_RATINGS_TSV = "https://www.eloratings.net/World.tsv"
ELO_TEAMS_TSV = "https://www.eloratings.net/en.teams.tsv"
WIKI_WC = "https://en.wikipedia.org/wiki/2026_FIFA_World_Cup"
ODDSCHECKER_WC = "https://www.oddschecker.com/football/world-cup"
FIFA_RANKING_WIKI = "https://en.wikipedia.org/wiki/FIFA_Men%27s_World_Ranking"

# How far ahead to look for matches each day
LOOKAHEAD_DAYS = 2

# Weekly performance email day (0=Monday)
WEEKLY_EMAIL_WEEKDAY = 0

# ---------------------------------------------------------------- tournament
from datetime import date as _date  # noqa: E402
TOURNAMENT_START = _date(2026, 6, 11)
GROUP_STAGE_END = _date(2026, 6, 27)
FINAL_DATE = _date(2026, 7, 19)

# Stage multipliers (scoring): informational, used to prioritize warnings
STAGE_MULTIPLIER = {"group": 1, "knockout": 2, "final": 3}

# ---------------------------------------------------------------- emails
# User opted out of all emails (June 11) — the bot submits automatically,
# so emails are unnecessary. Flip to True to re-enable.
EMAILS_ENABLED = False
