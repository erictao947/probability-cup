"""Core probability model. Implements STRATEGY.md exactly.

Pipeline per match:
  Elo 3-way  ──┐
  Market 3-way ─┼─ weighted blend ─ market guard ─ clip/round ─ output
  Form 3-way  ──┘
Plus: knockout advance probability, and a Monte Carlo group simulator that
detects final-round motivation situations (dead rubbers, mutual-draw spots)
under the 2026 best-third-place rules.
"""

import logging
import math
import random

import config
from scrapers import elo_scraper, odds_scraper
from scrapers.team_names import normalize

log = logging.getLogger("engine")

DEFAULT_ELO = 1500  # unseen team (shouldn't happen at a World Cup)


# ----------------------------------------------------------------- Elo model

def elo_expected(d: float) -> float:
    """Two-way win expectation from rating difference."""
    return 1.0 / (1.0 + 10.0 ** (-d / 400.0))


def draw_prob(p_raw: float) -> float:
    p = config.DRAW_BASE - config.DRAW_SLOPE * abs(2.0 * p_raw - 1.0)
    return max(config.DRAW_MIN, min(config.DRAW_MAX, p))


def elo_threeway(elo_home: float, elo_away: float,
                 home_adv: float = 0.0) -> dict:
    """{home, draw, away} from Elo ratings."""
    d = elo_home - elo_away + home_adv
    p_raw = elo_expected(d)
    p_d = draw_prob(p_raw)
    p_h = max(0.01, p_raw - p_d / 2.0)
    p_a = max(0.01, (1.0 - p_raw) - p_d / 2.0)
    s = p_h + p_d + p_a
    return {"home": p_h / s, "draw": p_d / s, "away": p_a / s}


def home_advantage(team: str, venue_country_hint: str = "") -> float:
    """Hosts playing at home get ELO_HOME_ADVANTAGE; everyone else 0.

    We treat 'is a host country' as the condition: in 2026 all of a host's
    matches up to (at least) the R32 are scheduled in its own country.
    """
    return config.ELO_HOME_ADVANTAGE if normalize(team) in {
        normalize(t) for t in config.HOST_COUNTRIES} else 0.0


# ------------------------------------------------------------------ blending

def blend(p_market: "dict | None", p_elo: dict, p_form: dict) -> dict:
    w = dict(config.WEIGHTS)
    if p_market is None:
        total = w["elo"] + w["form"]
        w = {"market": 0.0, "elo": w["elo"] / total, "form": w["form"] / total}
    out = {}
    for k in ("home", "draw", "away"):
        out[k] = (w["market"] * (p_market[k] if p_market else 0.0)
                  + w["elo"] * p_elo[k]
                  + w["form"] * p_form[k])
    s = sum(out.values())
    return {k: v / s for k, v in out.items()}


def market_guard(p: dict, p_market: "dict | None") -> "tuple[dict, list]":
    """Never deviate more than MARKET_GUARD_PP from vig-free market."""
    if p_market is None:
        return p, []
    warnings = []
    guarded = dict(p)
    for k in ("home", "draw", "away"):
        dev = guarded[k] - p_market[k]
        if abs(dev) > config.MARKET_GUARD_PP:
            warnings.append(
                f"model {k} prob {guarded[k]:.0%} deviated "
                f"{dev:+.0%} from market {p_market[k]:.0%}; capped")
            guarded[k] = p_market[k] + math.copysign(
                config.MARKET_GUARD_PP, dev)
    s = sum(guarded.values())
    return {k: v / s for k, v in guarded.items()}, warnings


def clip_and_round(p: dict) -> dict:
    """Clip to [floor, ceil], round to whole % summing to exactly 100."""
    clipped = {k: max(config.PROB_FLOOR, min(config.PROB_CEIL, v))
               for k, v in p.items()}
    s = sum(clipped.values())
    clipped = {k: v / s for k, v in clipped.items()}
    # largest-remainder rounding to integer percents
    floors = {k: int(clipped[k] * 100) for k in clipped}
    remainder = 100 - sum(floors.values())
    by_frac = sorted(clipped, key=lambda k: (clipped[k] * 100) % 1,
                     reverse=True)
    for k in by_frac[:remainder]:
        floors[k] += 1
    return {k: floors[k] / 100.0 for k in floors}


# ------------------------------------------------------------- main per-match

def predict_match(match: dict, elo_ratings: dict,
                  motivation: "dict | None" = None) -> dict:
    """Full prediction for one match.

    Returns {p: {home,draw,away}, p_market, p_elo, p_form, p_home_advance,
             p_away_advance, warnings: [str], sources_used: [str]}
    """
    home, away = match["home"], match["away"]
    warnings = []
    sources = []

    eh = elo_ratings.get(normalize(home))
    ea = elo_ratings.get(normalize(away))
    if eh is None:
        warnings.append(f"no Elo rating for {home}; using {DEFAULT_ELO}")
        eh = DEFAULT_ELO
    if ea is None:
        warnings.append(f"no Elo rating for {away}; using {DEFAULT_ELO}")
        ea = DEFAULT_ELO
    adv = home_advantage(home) - home_advantage(away)

    p_elo = elo_threeway(eh, ea, adv)
    sources.append("elo")

    # form = Elo perturbation
    f = elo_scraper.get_form_delta(home) - elo_scraper.get_form_delta(away)
    p_form = elo_threeway(eh + config.FORM_ELO_MULT * f / 2.0,
                          ea - config.FORM_ELO_MULT * f / 2.0, adv)
    sources.append("form")

    dec = odds_scraper.get_odds(match)
    p_market = None
    if dec:
        p_market = odds_scraper.remove_vig(dec)
        sources.append(f"market:{dec.get('provider', '?')}")
    else:
        warnings.append("no market odds available — Elo-weighted blend")

    # motivation adjustments act on the Elo/Form components (group endgame)
    if motivation:
        for vec in (p_elo, p_form):
            _apply_motivation(vec, motivation)
        warnings.extend(motivation.get("notes", []))

    p = blend(p_market, p_elo, p_form)
    p, guard_warnings = market_guard(p, p_market)
    warnings.extend(guard_warnings)
    p = clip_and_round(p)

    # knockout advance probabilities
    d = (eh - ea) + adv
    p_shootout_home = 1.0 / (1.0 + 10.0 ** (-d / config.SHOOTOUT_ELO_DIVISOR))
    p_home_adv = min(0.98, max(0.02,
                     p["home"] + p["draw"] * p_shootout_home))
    p_away_adv = min(0.98, max(0.02,
                     p["away"] + p["draw"] * (1.0 - p_shootout_home)))

    return {
        "p": p,
        "p_market": p_market,
        "p_elo": p_elo,
        "p_form": p_form,
        "p_home_advance": round(p_home_adv, 2),
        "p_away_advance": round(p_away_adv, 2),
        "warnings": warnings,
        "sources_used": sources,
        "elo_home": eh,
        "elo_away": ea,
    }


def _apply_motivation(vec: dict, motivation: dict):
    """Mutates a 3-way vector per STRATEGY.md motivation rules, renormalizes."""
    kind = motivation.get("kind")
    if kind == "dead_rubber":
        vec["draw"] += config.DEAD_RUBBER_DRAW_BOOST
        mid = (vec["home"] + vec["away"]) / 2.0
        vec["home"] = 0.9 * vec["home"] + 0.1 * mid
        vec["away"] = 0.9 * vec["away"] + 0.1 * mid
    elif kind == "mutual_draw":
        vec["draw"] += config.MUTUAL_DRAW_BOOST
    elif kind == "needy_team":
        needy = motivation.get("needy")  # "home" or "away"
        if needy in ("home", "away"):
            take = min(config.NEEDY_TEAM_BOOST, vec["draw"] - 0.02)
            vec["draw"] -= take
            vec[needy] += take
    s = sum(vec.values())
    for k in vec:
        vec[k] /= s


# ----------------------------------------------- group stage Monte Carlo

def simulate_groups(groups: dict, played: list, remaining: list,
                    elo_ratings: dict, n_sims: int = config.N_SIMULATIONS,
                    rng: "random.Random | None" = None) -> dict:
    """Joint simulation of all groups under 2026 best-third rules.

    groups: {group_letter: [team, team, team, team]}
    played: [{home, away, home_score, away_score}] completed group matches
    remaining: [{home, away}] unplayed group matches
    Returns {team: p_advance} plus {"_qualified": set, "_eliminated": set}
    (teams whose fate is decided in >=99% of sims).
    """
    rng = rng or random.Random(2026)
    team_group = {normalize(t): g for g, ts in groups.items() for t in ts}
    adv_count = {normalize(t): 0 for ts in groups.values() for t in ts}

    base = {}
    for m in remaining:
        h, a = normalize(m["home"]), normalize(m["away"])
        eh = elo_ratings.get(h, DEFAULT_ELO)
        ea = elo_ratings.get(a, DEFAULT_ELO)
        adv = home_advantage(h) - home_advantage(a)
        s = elo_expected(eh - ea + adv)
        base[(h, a)] = (config.TOTAL_GOALS_LAMBDA * s,
                        config.TOTAL_GOALS_LAMBDA * (1.0 - s))

    def poisson(lam: float) -> int:
        # Knuth's algorithm; lam <= ~4 here so it's fast
        L = math.exp(-lam)
        k, p = 0, 1.0
        while True:
            p *= rng.random()
            if p <= L:
                return k
            k += 1

    for _ in range(n_sims):
        pts = {t: 0 for t in adv_count}
        gd = {t: 0 for t in adv_count}
        gf = {t: 0 for t in adv_count}
        for m in played:
            h, a = normalize(m["home"]), normalize(m["away"])
            hs, as_ = m["home_score"], m["away_score"]
            _tally(pts, gd, gf, h, a, hs, as_)
        for (h, a), (lh, la) in base.items():
            hs, as_ = poisson(lh), poisson(la)
            _tally(pts, gd, gf, h, a, hs, as_)

        thirds = []
        for g, ts in groups.items():
            order = sorted((normalize(t) for t in ts),
                           key=lambda t: (pts[t], gd[t], gf[t],
                                          rng.random()),
                           reverse=True)
            adv_count[order[0]] += 1
            adv_count[order[1]] += 1
            thirds.append(order[2])
        thirds.sort(key=lambda t: (pts[t], gd[t], gf[t], rng.random()),
                    reverse=True)
        for t in thirds[:8]:
            adv_count[t] += 1

    probs = {t: c / n_sims for t, c in adv_count.items()}
    qualified = {t for t, p in probs.items() if p >= 0.99}
    eliminated = {t for t, p in probs.items() if p <= 0.01}
    probs["_qualified"] = qualified
    probs["_eliminated"] = eliminated
    return probs


def _tally(pts, gd, gf, h, a, hs, as_):
    if h in pts:
        gd[h] += hs - as_
        gf[h] += hs
        if hs > as_:
            pts[h] += 3
        elif hs == as_:
            pts[h] += 1
    if a in pts:
        gd[a] += as_ - hs
        gf[a] += as_
        if as_ > hs:
            pts[a] += 3
        elif hs == as_:
            pts[a] += 1


def detect_motivation(match: dict, groups: dict, played: list,
                      remaining: list, elo_ratings: dict) -> "dict | None":
    """Classify a FINAL-round group match's incentive situation.

    Returns a motivation dict for predict_match() or None. Only meaningful
    when each team has exactly one group match left.
    """
    h, a = normalize(match["home"]), normalize(match["away"])
    games_left = {}
    for m in remaining:
        for t in (normalize(m["home"]), normalize(m["away"])):
            games_left[t] = games_left.get(t, 0) + 1
    if games_left.get(h, 0) != 1 or games_left.get(a, 0) != 1:
        return None  # not the final round for these teams

    others = [m for m in remaining
              if not (normalize(m["home"]) == h and normalize(m["away"]) == a)]
    n = max(1000, config.N_SIMULATIONS // 5)  # cheaper conditional sims

    def adv_probs(forced_result):
        forced = [{"home": match["home"], "away": match["away"],
                   "home_score": forced_result[0],
                   "away_score": forced_result[1]}]
        sims = simulate_groups(groups, played + forced, others,
                               elo_ratings, n_sims=n,
                               rng=random.Random(hash(forced_result) & 0xffff))
        return sims.get(h, 0.0), sims.get(a, 0.0)

    h_win, a_lose = adv_probs((2, 0))
    h_draw, a_draw = adv_probs((1, 1))
    h_lose, a_win = adv_probs((0, 2))

    notes = []
    h_range = max(h_win, h_draw, h_lose) - min(h_win, h_draw, h_lose)
    a_range = max(a_win, a_draw, a_lose) - min(a_win, a_draw, a_lose)

    if h_range < 0.01 and a_range < 0.01:
        notes.append(f"DEAD RUBBER: result barely affects advancement for "
                     f"{match['home']} or {match['away']} (rotation likely)")
        return {"kind": "dead_rubber", "notes": notes}
    if h_draw >= 0.95 and a_draw >= 0.95 and (h_lose < 0.90 or a_lose < 0.90):
        notes.append(f"MUTUAL DRAW INCENTIVE: a draw advances both "
                     f"{match['home']} ({h_draw:.0%}) and {match['away']} "
                     f"({a_draw:.0%})")
        return {"kind": "mutual_draw", "notes": notes}
    if h_range >= 0.30 and a_range < 0.05:
        notes.append(f"MOTIVATION EDGE: {match['home']} needs a result, "
                     f"{match['away']} is safe")
        return {"kind": "needy_team", "needy": "home", "notes": notes}
    if a_range >= 0.30 and h_range < 0.05:
        notes.append(f"MOTIVATION EDGE: {match['away']} needs a result, "
                     f"{match['home']} is safe")
        return {"kind": "needy_team", "needy": "away", "notes": notes}
    return None
