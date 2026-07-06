"""Answer ANY platform question from its text.

classify_and_answer(question, ctx) -> {p, category, basis, flag}
ctx: home, away, p3 (blended {home,draw,away}), s (home Elo strength share),
lams (fitted goal lambdas), crowd (0-1 or None), p_home_advance/p_away_advance.

Models (see STRATEGY.md addendum):
- goals: independent Poisson (lam_h, lam_a) fitted to the blended 3-way
- count stats: per-team Poisson from WC base totals, mildly strength-tilted
- 'more than' H2H: tie counts as NO (the crowd's blind spot on low counts)
- player props: involvement-share priors blended 50/50 with the crowd
- every stat/player prop is blended toward the crowd (model error insurance);
  result/goals markets are not (they're already market-anchored upstream)
"""

import logging
import math
import re

import config
from scrapers.team_names import same_team

log = logging.getLogger("props")

# World Cup per-match base totals, both teams combined (FIFA technical
# reports 2018/2022, rounded conservatively)
BASE = {"corners": 9.5, "fouls": 25.0, "cards": 3.8, "sot": 8.5,
        "offsides": 3.2, "goals": 2.6}
H2_SHARE = {"goals": 0.56, "corners": 0.54, "sot": 0.54, "fouls": 0.52,
            "cards": 0.62, "offsides": 0.50}

# How strongly the stat follows the stronger team (s - 0.5 doubled, capped).
# Deliberately mild: stat/strength correlations are weak in real WC data.
TILT = {"corners": 0.32, "sot": 0.35, "offsides": 0.05,
        "fouls": -0.06, "cards": -0.10, "goals": 0.0}

PEN_RATE = 0.40        # penalties per match (post-VAR WCs: 0.45, 0.36)
RED_RATE = 0.06        # red cards per match

# player involvement-share priors (fallback when ESPN lookup fails)
SHARE_GA = 0.45        # goal+assist involvement share of team goals
SHARE_GOAL = 0.30      # goals only
PLAYER_SOT_SHARE = 0.25  # share of team shots on target

# International context dampening: club rates overstate WC involvement
# (backtest on 32 settled player-prop rows: damp=0.55 reduces player Brier by ~8%)
WC_INT_DAMPENING = 0.55

# scaling anchors for ESPN per-game club rates -> this match's context
CLUB_GOALS_BASELINE = 1.45   # typical club team goals/match behind the rates
CLUB_SOT_BASELINE = 4.25     # typical club team SOT/match

# Consensus-anchored prior weights (how much to trust the sharp crowd
# `prediction_average` vs our own model, BEFORE per-category learning).
# Evidence (June 12 backtest): the consensus is sharp and beats our raw model
# on most prop categories, so we anchor to it and keep model weight only where
# we have a structural edge. Market-driven result/goals keep more model weight
# (sharp closing lines beat the casual consensus over a full tournament).
# props_tracker.optimize_blends() overrides any of these from realized results.
CROWD_W_RESULT = 0.15        # result, advance — trust the betting market
CROWD_W_GOALS = 0.30         # totals/BTTS/team-scores/halves (Poisson model)
CROWD_W_STATS = 0.40         # stat H2H / counts / discipline — consensus sharp
CROWD_W_PLAYER = 0.55        # player prop WITHOUT data (prior only)
CROWD_W_PLAYER_DATA = 0.40   # player prop WITH real ESPN rates
CROWD_W_UNCLASS = 0.80
CROWD_W_MIN, CROWD_W_MAX = 0.05, 0.85

PROP_FLOOR, PROP_CEIL = 0.03, 0.97
MAXK = 26


# ------------------------------------------------------------ poisson utils

def _pmf(k: int, lam: float) -> float:
    return math.exp(-lam) * lam ** k / math.factorial(k)


def p_ge(lam: float, k: int) -> float:
    return 1.0 - sum(_pmf(i, lam) for i in range(k))


def p_le(lam: float, k: int) -> float:
    return sum(_pmf(i, lam) for i in range(k + 1))


def p_a_gt_b(lam_a: float, lam_b: float) -> float:
    """P(Pois(a) > Pois(b)); ties excluded (resolve as NO)."""
    pa = [_pmf(i, lam_a) for i in range(MAXK)]
    pb = [_pmf(i, lam_b) for i in range(MAXK)]
    cdf_b = [sum(pb[:i]) for i in range(MAXK + 1)]
    return sum(pa[i] * cdf_b[i] for i in range(MAXK))


def p_tie(lam_a: float, lam_b: float) -> float:
    return sum(_pmf(i, lam_a) * _pmf(i, lam_b) for i in range(MAXK))


def fit_goal_lambdas(p3: dict) -> "tuple[float, float]":
    """Grid-fit independent Poisson to a blended {home,draw,away} vector."""
    best, best_err = (1.3, 1.3), 9.0
    grid = [0.15 + 0.05 * i for i in range(64)]
    for lh in grid:
        ph_ = [_pmf(i, lh) for i in range(11)]
        for la in grid:
            pa_ = [_pmf(i, la) for i in range(11)]
            p_draw = sum(ph_[i] * pa_[i] for i in range(11))
            p_home = sum(ph_[i] * sum(pa_[:i]) for i in range(1, 11))
            err = ((p_home - p3["home"]) ** 2 + (p_draw - p3["draw"]) ** 2
                   + ((1 - p_home - p_draw) - p3["away"]) ** 2)
            if err < best_err:
                best, best_err = (lh, la), err
    return best


_TEAMSTATS_CACHE = None
TEAM_PRIOR_GAMES = 3.0   # shrinkage: team rate vs league avg (Bayesian games)
# which stats are "for"-only (committed by the team) vs for/against pairs
_FOR_AGAINST = {"corners", "sot"}


def _team_stats():
    global _TEAMSTATS_CACHE
    if _TEAMSTATS_CACHE is None:
        try:
            from scrapers import matchstats_scraper
            _TEAMSTATS_CACHE = matchstats_scraper.get_team_stats()
        except Exception:  # noqa: BLE001
            _TEAMSTATS_CACHE = {}
    return _TEAMSTATS_CACHE


def _league_avg(stat: str) -> "float | None":
    lg = (_team_stats().get("_league") or {})
    return lg.get(stat)


def _team_rate(team: str, stat: str, side: str) -> "float | None":
    """Shrunk per-team per-match rate for a stat. side='for' or 'against'.
    Returns None if no data and no league avg."""
    ts = _team_stats()
    league = _league_avg(stat)
    d = ts.get(team)
    if stat in _FOR_AGAINST:
        key = f"{stat}_{side}"
    else:                       # fouls/cards/offsides: own-team count only
        key = stat
    if not d or not d.get("games") or key not in d:
        return league
    g = d["games"]
    obs = d[key]
    if league is None:
        return obs / g
    # Bayesian shrink toward league average
    return (obs + TEAM_PRIOR_GAMES * league) / (g + TEAM_PRIOR_GAMES)


def stat_lambdas(stat: str, s: float,
                 home: str = "", away: str = "") -> "tuple[float, float]":
    """Per-team expected count (home, away) for a stat.

    Uses real per-team tournament rates (shrunk to league avg) when available,
    otherwise the historical base rate split by Elo strength share `s`.
    """
    if home and away:
        from scrapers.team_names import normalize
        h, a = normalize(home), normalize(away)
        if stat in _FOR_AGAINST:
            lh_f, la_a = _team_rate(h, stat, "for"), _team_rate(a, stat, "against")
            la_f, lh_a = _team_rate(a, stat, "for"), _team_rate(h, stat, "against")
            lh = _avg(lh_f, lh_a)   # home count: own attack + opp concedes
            la = _avg(la_f, la_a)
        else:
            lh = _team_rate(h, stat, "for")
            la = _team_rate(a, stat, "for")
        if lh is not None and la is not None:
            return max(0.2, lh), max(0.2, la)
    # fallback: historical base rate split by Elo
    league = _league_avg(stat)
    base = league * 2.0 if league else BASE[stat]
    share = 0.5 + TILT[stat] * (s - 0.5) * 2.0
    share = max(0.30, min(0.70, share))
    return base * share, base * (1.0 - share)


def _avg(x, y):
    vals = [v for v in (x, y) if v is not None]
    return sum(vals) / len(vals) if vals else None


def _clip(p: float) -> float:
    return max(PROP_FLOOR, min(PROP_CEIL, p))


# A featured player confirmed OUT of the starting XI can still sub in, so we
# shade their scoring/assist/SOT rate to a cameo fraction rather than zero. Only
# fires when ctx provides a lineup check that returns False (confirmed benched);
# unknown/unconfirmed (None) leaves the rate untouched. The crowd blend + clip
# downstream are the guardrails. This is the lineup-latency edge: the casual
# crowd is slow to mark down a benched star.
LINEUP_BENCH_FACTOR = 0.30


def _ref_factor(stat: str, ctx: dict) -> float:
    """Referee discipline multiplier for cards/fouls (1.0 otherwise). The
    referee agent supplies a shrunk, gated, bounded multiplier; applying it lets
    the crowd's ref-blind cards/fouls numbers be beaten."""
    fn = ctx.get("ref_mult")
    if fn is None or stat not in ("cards", "fouls"):
        return 1.0
    try:
        return fn(stat)
    except Exception:  # noqa: BLE001 — referee must never break a prediction
        return 1.0


def _lineup_factor(name: str, ctx: dict) -> float:
    fn = ctx.get("lineup_check")
    if fn is None or not name:
        return 1.0
    try:
        starting = fn(name)
    except Exception:  # noqa: BLE001 — lineup must never break a prediction
        return 1.0
    if starting is False:
        log.info("lineup: %s confirmed OUT — shading prop x%.2f",
                 name.strip(), LINEUP_BENCH_FACTOR)
        return LINEUP_BENCH_FACTOR
    return 1.0


# ------------------------------------------------------------- helpers

def _team_side(name: str, ctx: dict) -> "str | None":
    name = name.strip().strip("?,. ")
    name = re.sub(r"^the\s+", "", name)   # "the United States" -> "United States"
    if same_team(name, ctx["home"]):
        return "home"
    if same_team(name, ctx["away"]):
        return "away"
    return None


def _half(q: str) -> "str | None":
    if "first half" in q or "halftime" in q or "half time" in q or "1st half" in q:
        return "h1"
    if "second half" in q or "2nd half" in q:
        return "h2"
    return None


def _hf(stat: str, half: "str | None") -> float:
    if half == "h1":
        return 1.0 - H2_SHARE[stat]
    if half == "h2":
        return H2_SHARE[stat]
    return 1.0


def _stat_in(q: str) -> "str | None":
    for phrase, stat in (("shots on target", "sot"), ("shot on target", "sot"),
                         ("corner", "corners"), ("offside", "offsides"),
                         ("foul", "fouls"), ("card", "cards")):
        if phrase in q:
            return stat
    return None


_H2H_RE = re.compile(
    r"will (.+?) (?:have|commit|receive|finish with|end with|win|be awarded|"
    r"get|take|record) more [a-z ]*?than (.+?)(?:\s+in the .*half)?\??$")

_COUNT_RE = re.compile(
    r"will (.+?) (?:be caught offside|have|commit|receive|win|concede|take|"
    r"get|record|be shown)[a-z ]*?(?:(\d+) or (more|fewer)|at least (\d+))")

_TOTAL_COUNT_RE = re.compile(
    r"will there be (?:(\d+) or (more|fewer)|at least (\d+))")


# ----------------------------------------------------------------- engine

GOALS_CATS = {"total_goals", "btts", "btts_total", "team_goals",
              "team_scores", "goals_h2h", "clean_sheet", "ht_tied",
              "first_goal"}


def default_crowd_weight(cat: str, basis: str = "") -> float:
    """Consensus-anchored prior weight per category (before learning)."""
    if cat in ("result", "advance"):
        return CROWD_W_RESULT
    if cat in GOALS_CATS:
        return CROWD_W_GOALS
    if cat.startswith("player"):
        return CROWD_W_PLAYER_DATA if "ESPN" in basis else CROWD_W_PLAYER
    if cat == "unclassified":
        return CROWD_W_UNCLASS
    if cat.endswith(("_h2h", "_count")) or cat in (
            "pen_or_red", "penalty", "red_card", "combo"):
        return CROWD_W_STATS
    return CROWD_W_STATS  # any new/unknown category: lean on the consensus


_tuning_cache = None


def _tuned_crowd_weight(cat: str, basis: str) -> float:
    """Crowd weight with auto-learned per-category overrides
    (data/category_tuning.json, maintained by props_tracker.auto_tune)."""
    global _tuning_cache
    if _tuning_cache is None:
        import json as _json

        import config as _config
        f = _config.DATA_DIR / "category_tuning.json"
        try:
            _tuning_cache = _json.loads(f.read_text(encoding="utf-8")) \
                if f.exists() else {}
        except Exception:  # noqa: BLE001
            _tuning_cache = {}
    override = (_tuning_cache.get(cat) or {}).get("crowd_w")
    w = float(override) if override is not None \
        else default_crowd_weight(cat, basis)
    return min(CROWD_W_MAX, max(CROWD_W_MIN, w)) if w > 0 else 0.0


# Knockout questions added noise that breaks the classifiers: "(excluding own
# goals)", "in regulation (90 minutes + stoppage time)", jersey "(#10)", and a
# player's team in parens "(United States)". Strip it so the existing regexes
# match; the scope is our default 90-min anyway and ESPN resolves the player.
_NOISE_RE = [
    re.compile(r"\s*\(excluding own goals\)"),
    re.compile(r"\s+in regulation \(90 minutes \+ stoppage time\)"),
    re.compile(r"\s+in regulation(?: time)?"),
    re.compile(r"\s*\(#\d+\)"),
    re.compile(r"\s*\([A-Z][A-Za-z. ]+(?:,\s*#?\d+)?\)"),  # (Country[, #10])
]


def _strip_noise(q: str) -> str:
    for rx in _NOISE_RE:
        q = rx.sub("", q)
    return re.sub(r"\s+", " ", q).strip()


def classify_and_answer(question: str, ctx: dict) -> dict:
    res = _answer(_strip_noise(question).lower().strip(), ctx)
    crowd = ctx.get("crowd")
    model_p, cat, basis, flag = res            # raw model probability
    p = model_p
    w = _tuned_crowd_weight(cat, basis) if crowd is not None else 0.0
    if w:
        p = (1 - w) * model_p + w * crowd
        basis += f" | blended {int(w*100)}% toward consensus {crowd:.0%}"
    if getattr(config, "AGGRESSIVE", False):
        # Variance-seeking: sharpen toward the extremes, bypass calibration
        # (which shrinks) so it cannot neutralize the sharpening.
        p = 0.5 + config.SHARPEN_K * (p - 0.5)
        basis += f" | AGGRESSIVE sharpen x{config.SHARPEN_K}"
    else:
        # global calibration correction (identity until enough settled data)
        try:
            import calibration
            cal = calibration.apply(p)
            if abs(cal - p) > 1e-6:
                basis += f" | calibrated {p:.0%}->{cal:.0%}"
            p = cal
        except Exception:  # noqa: BLE001 — calibration must never break
            pass
    return {"p": round(_clip(p), 2), "model_p": round(_clip(model_p), 2),
            "category": cat, "basis": basis, "flag": flag}


def _player_ctx(name_lower: str, ctx: dict) -> "dict | None":
    """ESPN profile + which side the player's nation is, or None.

    The question text is lowercased; recover the original-case name from
    ctx['question_raw'] so the search query keeps diacritics/case.
    """
    fn = ctx.get("player_lookup")
    if fn is None:
        return None
    raw = ctx.get("question_raw", "")
    name = name_lower
    m = re.search(re.escape(name_lower), raw, re.IGNORECASE)
    if m:
        name = raw[m.start():m.end()]
    prof = fn(name)
    if not prof or not prof.get("games"):
        return None
    side = _team_side(prof.get("citizenship", ""), ctx)
    return {**prof, "side": side}


def _answer(q: str, ctx: dict) -> tuple:
    """-> (raw_p, category, basis, flag)"""
    p3, s = ctx["p3"], ctx["s"]
    lam_h, lam_a = ctx["lams"]
    half = _half(q)

    # ---- specific combo: both teams score AND total goals ----------------
    if "both teams" in q and "score" in q and re.search(r"\d+ or more total goals", q):
        k = int(re.search(r"(\d+) or more total goals", q).group(1))
        p = _p_btts_and_total(lam_h, lam_a, k)
        return p, "btts_total", f"joint Poisson λ=({lam_h:.2f},{lam_a:.2f})", False

    # ---- generic AND combo ------------------------------------------------
    if " and " in q and not re.search(r"(both teams|or a red|or red)", q):
        parts = re.split(r"\s+and\s+", q, maxsplit=1)
        if len(parts) == 2 and ("will" in parts[1] or "score" in parts[1]):
            p1, c1, b1, f1 = _answer(parts[0] if parts[0].startswith("will")
                                     else "will " + parts[0], ctx)
            q2 = parts[1] if parts[1].startswith("will") else "will " + parts[1]
            p2, c2, b2, f2 = _answer(q2, ctx)
            if c1 != "unclassified" and c2 != "unclassified":
                p = min(min(p1, p2), p1 * p2 * 1.15)  # mild + correlation
                return p, "combo", f"{c1}({p1:.0%}) AND {c2}({p2:.0%})", True

    # ---- match result -----------------------------------------------------
    m = re.search(r"will (.+?) (?:win the match|win the game|defeat|beat|win)"
                  r"\b", q)
    if m and not _stat_in(q) and "both halves" not in q and "each half" not in q:
        side = _team_side(m.group(1), ctx)
        if side:
            return p3[side], "result", "blended W/D/L model", False
    if re.search(r"(end in a draw|match be a draw|end level|be drawn)", q) \
            and half is None:
        return p3["draw"], "result", "blended draw model", False
    if "halftime" in q and ("tied" in q or "draw" in q or "level" in q):
        f = _hf("goals", "h1")
        p = p_tie(lam_h * f, lam_a * f)
        return p, "ht_tied", f"Poisson HT tie λ=({lam_h*f:.2f},{lam_a*f:.2f})", False
    m = re.search(r"will (.+?) be (?:winning|leading|ahead)", q)
    if m and half == "h1":
        side = _team_side(m.group(1), ctx)
        if side:
            f = _hf("goals", "h1")
            la = (lam_h if side == "home" else lam_a) * f
            lb = (lam_a if side == "home" else lam_h) * f
            return (p_a_gt_b(la, lb), "ht_lead",
                    f"P(Pois({la:.2f})>Pois({lb:.2f})) tie=NO", False)
    if re.search(r"(advance|qualify|progress|reach the next)", q):
        mm = re.search(r"will (.+?) (?:advance|qualify|progress|reach)", q)
        if mm:
            side = _team_side(mm.group(1), ctx)
            key = f"p_{side}_advance" if side else None
            if key and key in ctx:
                return ctx[key], "advance", "win + draw*shootout model", False

    # ---- knockout extra time / penalty shootout ----------------------------
    # "Will the match go to extra time?" = P(draw at 90 min)
    if re.search(r"(go to extra time|extra time|overtime)", q) \
            and not re.search(r"(goal|score|shot|corner|card|foul)", q):
        return p3["draw"], "et_extra_time", "P(draw at 90min) from blend", False
    # "Will the match be decided by penalties?" or "penalty shootout"
    if re.search(r"(penalty shootout|decided by penalt|go to penalt"
                 r"|settled on penalt)", q):
        # ~45% of knockout ET games go to penalties (WC historical)
        return round(p3["draw"] * 0.45, 3), "et_penalties", \
            "P(draw FT) * 0.45 ET->pens rate", False

    # ---- penalty / red card -----------------------------------------------
    if "penalty" in q and "red card" in q:
        return (1 - math.exp(-PEN_RATE - RED_RATE), "pen_or_red",
                f"WC base rates {PEN_RATE}+{RED_RATE}/match", False)
    if "red card" in q and ("shown" in q or "be a red" in q or "any red" in q):
        return 1 - math.exp(-RED_RATE), "red_card", "WC base rate", False
    if "penalty" in q and ("awarded" in q or "given" in q):
        return 1 - math.exp(-PEN_RATE), "penalty", "WC base rate", False

    # ---- first goal ---------------------------------------------------------
    m = re.search(r"will (.+?) score the first goal", q)
    if m:
        side = _team_side(m.group(1), ctx)
        if side:
            lam = lam_h if side == "home" else lam_a
            p_any = 1 - math.exp(-(lam_h + lam_a))
            return (lam / (lam_h + lam_a)) * p_any, "first_goal", \
                "Poisson race", False

    # ---- goals: totals -------------------------------------------------------
    lam_t = (lam_h + lam_a) * _hf("goals", half)
    scope = "match" if half is None else half
    m = re.search(r"(\d+) or fewer total goals", q)
    if m:
        return (p_le(lam_t, int(m.group(1))), "total_goals",
                f"Poisson {scope} total λ={lam_t:.2f}", False)
    m = re.search(r"(\d+) or more total goals", q)
    if m:
        return (p_ge(lam_t, int(m.group(1))), "total_goals",
                f"Poisson {scope} total λ={lam_t:.2f}", False)
    m = re.search(r"more than (\d+(?:\.\d+)?) (?:total )?goals", q)
    if m:
        return (p_ge(lam_t, int(float(m.group(1))) + 1), "total_goals",
                f"Poisson {scope} total λ={lam_t:.2f}", False)
    m = re.search(r"have (\d+) or more (?:total )?goals", q)
    if m and "half" in q:
        return (p_ge(lam_t, int(m.group(1))), "total_goals",
                f"Poisson {scope} total λ={lam_t:.2f}", False)
    if "both teams" in q and "score" in q and not _stat_in(q):
        f = _hf("goals", half)
        p = (1 - math.exp(-lam_h * f)) * (1 - math.exp(-lam_a * f))
        return p, "btts", f"Poisson λ=({lam_h:.2f},{lam_a:.2f})", False

    # ---- goals H2H ("score more goals than") ------------------------------
    m = re.search(r"will (.+?) score more goals than (.+?)"
                  r"(?:\s+in the (?:first|second) half)?\??$", q)
    if m:
        side_a = _team_side(m.group(1), ctx)
        side_b = _team_side(m.group(2), ctx)
        if side_a and side_b and side_a != side_b:
            f = _hf("goals", half)
            la = (lam_h if side_a == "home" else lam_a) * f
            lb = (lam_h if side_b == "home" else lam_a) * f
            return (p_a_gt_b(la, lb), "goals_h2h",
                    f"P(Pois({la:.2f})>Pois({lb:.2f})) tie=NO "
                    f"(tie={p_tie(la, lb):.0%})", False)

    # ---- team goals -----------------------------------------------------------
    m = re.search(r"will (.+?) score (?:at least (\d+)|(\d+) or more) goals?", q)
    if m:
        side = _team_side(m.group(1), ctx)
        k = int(m.group(2) or m.group(3))
        if side:
            lam = (lam_h if side == "home" else lam_a) * _hf("goals", half)
            return (p_ge(lam, k), "team_goals",
                    f"Poisson λ={lam:.2f} ≥{k}", False)
    m = re.search(r"will (.+?) score(?: a goal)?(?: at least 1 goal)?(?: in the (?:first|second) half| in the match)?\s*(?:\(excluding own goals\))?\??$", q)
    if m:
        name = m.group(1)
        side = _team_side(name, ctx)
        if side:
            lam = (lam_h if side == "home" else lam_a) * _hf("goals", half)
            return (1 - math.exp(-lam), "team_scores",
                    f"Poisson λ={lam:.2f}", False)
        # player to score
        pl = _player_ctx(name, ctx)
        hf = _hf("goals", half)
        if pl and pl.get("g_pg") is not None:
            lam_team = (lam_h if pl["side"] == "home"
                        else lam_a if pl["side"] == "away"
                        else (lam_h + lam_a) / 2)
            factor = max(0.4, min(2.0, lam_team / CLUB_GOALS_BASELINE))
            rate = pl["g_pg"] * factor * hf * WC_INT_DAMPENING \
                * _lineup_factor(name, ctx)
            return (1 - math.exp(-rate), "player_goal",
                    f"ESPN {pl['name']}: {pl['g_pg']:.2f} g/gm over "
                    f"{pl['games']} starts, x{factor:.2f} matchup", False)
        p_h = 1 - math.exp(-SHARE_GOAL * lam_h * hf * WC_INT_DAMPENING)
        p_a = 1 - math.exp(-SHARE_GOAL * lam_a * hf * WC_INT_DAMPENING)
        return ((p_h + p_a) / 2, "player_goal",
                f"{SHARE_GOAL:.0%} involvement prior, team unknown", True)
    if "score or assist" in q:
        mm = re.search(r"will (.+?) score", q)
        name = mm.group(1) if mm else ""
        side = _team_side(name, ctx) if name else None
        if side is None:
            pl = _player_ctx(name, ctx) if name else None
            if pl and pl.get("g_pg") is not None:
                lam_team = (lam_h if pl["side"] == "home"
                            else lam_a if pl["side"] == "away"
                            else (lam_h + lam_a) / 2)
                factor = max(0.4, min(2.0, lam_team / CLUB_GOALS_BASELINE))
                rate = (pl["g_pg"] + pl["a_pg"]) * factor * WC_INT_DAMPENING \
                    * _lineup_factor(name, ctx)
                return (1 - math.exp(-rate), "player_ga",
                        f"ESPN {pl['name']}: {pl['g_pg']:.2f}g+"
                        f"{pl['a_pg']:.2f}a /gm, x{factor:.2f} matchup", False)
            p_h = 1 - math.exp(-SHARE_GA * lam_h * WC_INT_DAMPENING)
            p_a = 1 - math.exp(-SHARE_GA * lam_a * WC_INT_DAMPENING)
            return ((p_h + p_a) / 2, "player_ga",
                    f"{SHARE_GA:.0%} involvement prior, team unknown", True)
    if "clean sheet" in q:
        mm = re.search(r"will (.+?) keep", q)
        side = _team_side(mm.group(1), ctx) if mm else None
        if side:
            lam_opp = lam_a if side == "home" else lam_h
            return (math.exp(-lam_opp), "clean_sheet",
                    f"Poisson opp λ={lam_opp:.2f}", False)

    # ---- count-stat props -------------------------------------------------------
    stat = _stat_in(q)
    if stat:
        f = _hf(stat, half)
        sl_h, sl_a = stat_lambdas(stat, s, ctx.get("home", ""),
                                  ctx.get("away", ""))
        rf = _ref_factor(stat, ctx)   # referee discipline tilt (cards/fouls)
        sl_h, sl_a = sl_h * f * rf, sl_a * f * rf

        m = _H2H_RE.search(q)
        if m:
            side_a = _team_side(m.group(1), ctx)
            side_b = _team_side(m.group(2), ctx)
            if side_a and side_b and side_a != side_b:
                la = sl_h if side_a == "home" else sl_a
                lb = sl_h if side_b == "home" else sl_a
                return (p_a_gt_b(la, lb), f"{stat}_h2h",
                        f"P(Pois({la:.1f})>Pois({lb:.1f})) tie=NO "
                        f"(tie={p_tie(la, lb):.0%})", False)

        # "will both teams have at least 1 shot on target" (before _COUNT_RE,
        # whose team-name group would otherwise swallow "both teams")
        if "both teams" in q:
            m2 = re.search(r"at least (\d+)|(\d+) or more", q)
            k = int(m2.group(1) or m2.group(2)) if m2 else 1
            p = p_ge(sl_h, k) * p_ge(sl_a, k)
            return (p, f"{stat}_count",
                    f"both Pois({sl_h:.1f}),Pois({sl_a:.1f}) ≥{k}", False)

        m = _TOTAL_COUNT_RE.search(q)
        if m:
            k = int(m.group(1) or m.group(3))
            direction = m.group(2) or "more"
            lam = sl_h + sl_a
            p = p_ge(lam, k) if direction == "more" else p_le(lam, k)
            return p, f"{stat}_count", f"Poisson total λ={lam:.2f}", False

        m = _COUNT_RE.search(q)
        if m:
            tname = m.group(1)
            k = int(m.group(2) or m.group(4))
            direction = m.group(3) or "more"
            side = _team_side(tname, ctx)
            if side:
                lam = sl_h if side == "home" else sl_a
                p = p_ge(lam, k) if direction == "more" else p_le(lam, k)
                return p, f"{stat}_count", f"Poisson λ={lam:.2f}", False
            # player stat prop (e.g. "Will Xhaka have at least 1 SOT?")
            if stat == "sot":
                pl = _player_ctx(tname, ctx)
                if pl and pl.get("sog_pg") is not None:
                    team_sot = (sl_h if pl["side"] == "home"
                                else sl_a if pl["side"] == "away"
                                else (sl_h + sl_a) / 2) / max(f, 1e-9)
                    factor = max(0.4, min(2.0, team_sot / CLUB_SOT_BASELINE))
                    lam_p = pl["sog_pg"] * factor * f * WC_INT_DAMPENING \
                        * _lineup_factor(tname, ctx)
                    p = p_ge(lam_p, k) if direction == "more" else p_le(lam_p, k)
                    return (p, "player_sot",
                            f"ESPN {pl['name']}: {pl['sog_pg']:.2f} SOT/gm "
                            f"over {pl['games']} starts, x{factor:.2f}", False)
                lam_p = PLAYER_SOT_SHARE * (sl_h + sl_a) / 2 * WC_INT_DAMPENING
                p = p_ge(lam_p, k) if direction == "more" else p_le(lam_p, k)
                return p, "player_sot", f"Poisson λ={lam_p:.2f} (prior)", True

    # ---- knockout question types (Poisson-derived from goal/card lambdas) ----
    lam_t = lam_h + lam_a
    gh1, gh2 = lam_t * (1 - H2_SHARE["goals"]), lam_t * H2_SHARE["goals"]
    if "each half" in q and "goal" in q:
        p = (1 - math.exp(-gh1)) * (1 - math.exp(-gh2))
        return p, "goals_each_half", "Poisson: score in both halves", False
    if "each half" in q and "card" in q:
        slh, sla = stat_lambdas("cards", s, ctx.get("home", ""), ctx.get("away", ""))
        tot = slh + sla
        c1, c2 = tot * (1 - H2_SHARE["cards"]), tot * H2_SHARE["cards"]
        p = (1 - math.exp(-c1)) * (1 - math.exp(-c2))
        return p, "cards_each_half", "Poisson: card in both halves", False
    if "odd number" in q and "goal" in q:
        return (sum(_pmf(k, lam_t) for k in range(1, MAXK, 2)),
                "goals_parity", f"P(odd total) λ={lam_t:.2f}", False)
    if "even number" in q and "goal" in q:
        return (sum(_pmf(k, lam_t) for k in range(0, MAXK, 2)),
                "goals_parity", f"P(even total) λ={lam_t:.2f}", False)
    if "decided by exactly one goal" in q:
        p = sum(_pmf(i, lam_h) * _pmf(j, lam_a)
                for i in range(MAXK) for j in range(MAXK) if abs(i - j) == 1)
        return p, "margin_one", "P(|margin|=1)", False
    if "first goal" in q and "second half" in q:
        return (math.exp(-gh1) * (1 - math.exp(-gh2)),
                "first_goal_h2", "P(no H1 goal)*P(H2 goal)", False)
    if "second half" in q and "more goals than the first" in q:
        return (p_a_gt_b(gh2, gh1), "h2_gt_h1", "P(H2>H1 goals)", False)
    if "both halves" in q and "same number of goals" in q:
        return (p_tie(gh1, gh2), "halves_equal", "P(H1==H2 goals)", False)
    if "play the entire match" in q or "play the full" in q:
        # starter usually plays ~full; ride the crowd heavily (flag True)
        return 0.62, "player_plays", "starter plays-90 prior", True
    if "any player" in q and re.search(r"2 or more goals|score twice|brace", q):
        pa = 1 - math.exp(-lam_h) - lam_h * math.exp(-lam_h)   # P(home>=2)
        pb = 1 - math.exp(-lam_a) - lam_a * math.exp(-lam_a)
        p = 1 - (1 - 0.4 * pa) * (1 - 0.4 * pb)  # ~40% of a team's 2+ is one man
        return p, "any_brace", "P(a player braces) proxy", True
    if re.search(r"(\d+) or more total shots", q):  # on AND off target
        k = int(re.search(r"(\d+) or more total shots", q).group(1))
        base = (_league_avg("shots") or 12.5) * 2.0   # both teams
        return p_ge(base, k), "shots_count", f"Poisson total shots λ={base:.1f}", False

    return 0.5, "unclassified", "UNCLASSIFIED", True


def _p_btts_and_total(lam_h: float, lam_a: float, k: int) -> float:
    """P(home≥1 ∧ away≥1 ∧ home+away≥k), exact double sum."""
    p = 0.0
    for i in range(1, MAXK):
        for j in range(1, MAXK - i):
            if i + j >= k:
                p += _pmf(i, lam_h) * _pmf(j, lam_a)
    return p
