"""Dry run with built-in sample data + live smoke tests. No state mutation
except an optional test email.

Run:  python3 test_mode.py            (offline unit checks + live smoke test)
      python3 test_mode.py --email    (also send a real test email)
"""

import argparse
import logging
import sys
from datetime import datetime, timezone

import config
import email_sender
import prediction_engine as engine
import safety_checks
from scrapers import elo_scraper, odds_scraper, schedule_scraper

logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
log = logging.getLogger("test")

PASS, FAIL = "✅", "❌"
failures = []


def check(name: str, ok: bool, detail: str = ""):
    print(f"{PASS if ok else FAIL} {name}" + (f" — {detail}" if detail else ""))
    if not ok:
        failures.append(name)


SAMPLE_ELO = {"Brazil": 1991, "San Marino": 879, "Denmark": 1701,
              "Switzerland": 1730, "Argentina": 2115, "Saudi Arabia": 1495,
              "Mexico": 1786, "South Africa": 1605, "United States": 1746}


def offline_tests():
    print("\n--- offline model tests ---")

    # Brier formula sanity (contest examples)
    check("Brier(0.75, yes) == 0.0625",
          abs(safety_checks.brier(0.75, 1) - 0.0625) < 1e-12)
    check("Brier(1.0, no) == 1.0 (max penalty)",
          abs(safety_checks.brier(1.0, 0) - 1.0) < 1e-12)

    # Extreme favorite: Brazil vs San Marino
    m = {"id": "t1", "home": "Brazil", "away": "San Marino", "stage": "group",
         "utc_datetime": datetime(2026, 6, 15, 18, tzinfo=timezone.utc),
         "odds": None, "venue": "Test", "completed": False, "status": "pre"}
    pred = engine.predict_match(m, SAMPLE_ELO)
    p = pred["p"]
    check("extreme favorite capped at 98%", p["home"] <= 0.98, f"{p}")
    check("extreme favorite >= 90%", p["home"] >= 0.90, f"{p['home']:.0%}")
    check("sums to 100%", round(sum(p.values()) * 100) == 100)

    # Even match: Denmark vs Switzerland
    m2 = dict(m, id="t2", home="Denmark", away="Switzerland")
    p2 = engine.predict_match(m2, SAMPLE_ELO)["p"]
    check("even match near 50/50", abs(p2["home"] - p2["away"]) < 0.12, f"{p2}")
    check("even match draw 24-32%", 0.24 <= p2["draw"] <= 0.32,
          f"draw={p2['draw']:.0%}")

    # Upset robustness: Argentina vs Saudi Arabia stays sane
    m3 = dict(m, id="t3", home="Argentina", away="Saudi Arabia")
    p3 = engine.predict_match(m3, SAMPLE_ELO)["p"]
    check("big favorite not overconfident", 0.70 <= p3["home"] <= 0.95, f"{p3}")

    # Knockout advance numbers
    m4 = dict(m3, id="t4", stage="knockout")
    pr4 = engine.predict_match(m4, SAMPLE_ELO)
    check("advance prob > 90-min win prob",
          pr4["p_home_advance"] > pr4["p"]["home"])
    check("advance probs ~complementary",
          abs(pr4["p_home_advance"] + pr4["p_away_advance"] - 1.0) < 0.05)

    # Market blending + vig removal
    dec = {"home": 1.45, "draw": 4.4, "away": 7.5, "provider": "test"}
    fair = odds_scraper.remove_vig(dec)
    check("vig removal sums to 1", abs(sum(fair.values()) - 1.0) < 1e-9)
    m5 = dict(m, id="t5", home="Mexico", away="South Africa", odds=dec)
    pr5 = engine.predict_match(m5, SAMPLE_ELO)
    check("market source used",
          any(s.startswith("market") for s in pr5["sources_used"]))
    check("blend within guard of market",
          abs(pr5["p"]["home"] - fair["home"]) <= config.MARKET_GUARD_PP + 0.02)

    # Host home advantage applies
    pr_host = engine.predict_match(
        dict(m, id="t6", home="Mexico", away="South Africa"), SAMPLE_ELO)
    d_neutral = engine.elo_threeway(1786, 1605, 0)
    check("host bump increases home win prob",
          pr_host["p_elo"]["home"] > d_neutral["home"])

    # Group simulator: tiny 1-group world
    groups = {"A": ["Brazil", "Denmark", "Switzerland", "San Marino"]}
    sims = engine.simulate_groups(
        groups, [], [{"home": h, "away": a} for h, a in
                     [("Brazil", "Denmark"), ("Switzerland", "San Marino"),
                      ("Brazil", "Switzerland"), ("Denmark", "San Marino"),
                      ("Brazil", "San Marino"), ("Denmark", "Switzerland")]],
        SAMPLE_ELO, n_sims=2000)
    check("sim: Brazil heavy favorite to finish top-2",
          sims["Brazil"] > 0.85, f"{sims['Brazil']:.0%}")
    check("sim: San Marino near zero", sims["San Marino"] < 0.30,
          f"{sims['San Marino']:.0%}")

    # Validation catches a bad vector
    bad = {"p": {"home": 0.6, "draw": 0.3, "away": 0.3},
           "p_market": None, "p_home_advance": 0.5, "p_away_advance": 0.5}
    issues = safety_checks.validate_prediction(m, bad, {"eliminated": []})
    check("validator catches sum != 100%",
          any("sum" in i for i in issues))

    # Eliminated team detection
    issues2 = safety_checks.validate_prediction(
        m, engine.predict_match(m, SAMPLE_ELO),
        {"eliminated": ["San Marino"]})
    check("validator flags eliminated team",
          any("ELIMINATED" in i for i in issues2))

    # --- learning logic (deterministic) ---
    import calibration
    import props_tracker
    # blend optimizer: when model is perfect, it should pick ~0 consensus
    # weight; when consensus is perfect, ~1.
    mp = [0.9, 0.1, 0.8, 0.2] * 3       # model nails it
    cr = [0.5, 0.5, 0.5, 0.5] * 3       # consensus is useless 50/50
    out = [1, 0, 1, 0] * 3
    w_model, _, _ = props_tracker._best_weight(mp, cr, out)
    check("blend optimizer trusts a perfect model (w<=0.2)", w_model <= 0.2,
          f"w={w_model}")
    w_cons, _, _ = props_tracker._best_weight(cr, mp, out)
    check("blend optimizer trusts a perfect consensus (w>=0.8)", w_cons >= 0.8,
          f"w={w_cons}")
    # calibration is identity below the evidence gate.
    # Redirect CALIB_FILE to a throwaway temp path so the test NEVER touches
    # the live data/calibration.json (which the scheduler relies on).
    import json as _json
    import pathlib
    import tempfile
    _orig_calib_file = calibration.CALIB_FILE
    try:
        tf = pathlib.Path(tempfile.mkdtemp()) / "calibration.json"
        tf.write_text(_json.dumps({"a": 1.5, "b": 0.3, "n": 5}))
        calibration.CALIB_FILE = tf
        calibration._cache = None
        check("calibration is identity below n=40",
              abs(calibration.apply(0.7) - 0.7) < 1e-9)
    finally:
        calibration.CALIB_FILE = _orig_calib_file
        calibration._cache = None

    # platform crowd-signal extraction (API changed 2026-06-18:
    # prediction_average -> null, current_value at 50 default until close)
    from scrapers import platform_scraper as _ps
    check("crowd: prediction_average preferred when present",
          _ps._crowd_signal({"prediction_average": 67, "current_value": 50})
          == 67.0)
    check("crowd: flat-50 current_value is NOT a signal (model-only)",
          _ps._crowd_signal({"prediction_average": None,
                             "current_value": 50}) is None)
    check("crowd: diverged current_value IS used as crowd",
          _ps._crowd_signal({"prediction_average": None,
                             "current_value": 71}) == 71.0)
    check("crowd: missing both fields -> None",
          _ps._crowd_signal({}) is None)

    # --- specialist-agent roster (offline, deterministic) ---
    from agents import conditions as _cond
    check("conditions: altitude lifts goals, sea level neutral",
          _cond._altitude_mult(2240) > 1.0 and _cond._altitude_mult(40) == 1.0)
    check("conditions: heat suppresses, mild is neutral",
          _cond._heat_mult(33, 80) < 1.0 and _cond._heat_mult(20, 50) == 1.0)
    check("conditions: goals_mult clipped to [0.92,1.10]",
          0.92 <= _cond.ConditionsAgent().run(
              {"matches": [{"id": "m", "home": "Mexico", "away": "USA",
                            "venue": "Mexico City", "utc_datetime": None}]}
          )["data"]["m"]["goals_mult"] <= 1.10)

    from agents.redteam import validate_answer as _va
    check("redteam: valid answer passes", _va({"market_id": "m", "p": 0.6}) == [])
    check("redteam: out-of-clip blocked (fail closed)",
          _va({"market_id": "m", "p": 1.4}) != [])
    check("redteam: missing market_id blocked",
          any("market_id" in b for b in _va({"p": 0.5})))

    # referee edge: learned cards/fouls tendency, shrunk + gated + bounded
    from agents import referee as _ref
    _db = {"_league": {"cards_pm": 2.5, "fouls_pm": 22.0, "games": 40},
           "HighCardRef": {"games": 4, "cards": 20.0, "fouls": 100.0},
           "OneGameRef": {"games": 1, "cards": 6.0, "fouls": 30.0}}
    _m, _g = _ref._mult("HighCardRef", _db, "cards")
    check("referee: high-card ref -> multiplier > 1 (shrunk)",
          1.0 < _m <= _ref.MULT_HI, f"mult={_m}")
    check("referee: <2 games -> neutral (gated)",
          _ref._mult("OneGameRef", _db, "cards")[0] == 1.0)
    check("referee: ref_mult only applies when confirmed",
          _ref.ref_mult({"data": {"x": {"confirmed": False,
                                        "cards_mult": 1.3}}}, "x", "cards") == 1.0
          and _ref.ref_mult({"data": {"x": {"confirmed": True,
                                        "cards_mult": 1.3}}}, "x", "cards") == 1.3)
    import props_engine as _pe2
    check("referee: props _ref_factor only tilts cards/fouls",
          _pe2._ref_factor("sot", {"ref_mult": lambda s: 1.3}) == 1.0
          and _pe2._ref_factor("cards", {"ref_mult": lambda s: 1.3}) == 1.3)

    from agents import postmortem as _pm
    check("postmortem: category ownership maps to a modeler",
          _pm.owner("sot_count") == "count_modeler"
          and _pm.owner("total_goals") == "goals_modeler")
    check("postmortem: trust > 1 when agent beats crowd",
          _pm._trust({"n_vs_crowd": 100, "brier_ours": 0.20,
                      "brier_crowd": 0.24}) > 1.0)
    check("postmortem: trust < 1 when agent loses to crowd",
          _pm._trust({"n_vs_crowd": 100, "brier_ours": 0.26,
                      "brier_crowd": 0.22}) < 1.0)
    check("postmortem: trust neutral with no paired data",
          _pm._trust({"n_vs_crowd": 0}) == 1.0)

    import champion_challenger as _cc
    check("champion-challenger: noise is NOT promotable (n<30 or p>=.05)",
          not _cc._paired_test([0.2] * 5, [0.2] * 5)["n"] >= _cc.N_MIN
          or _cc._paired_test([0.2] * 5, [0.2] * 5)["p"] >= _cc.P_THRESHOLD)

    # sharpen math (flag-agnostic; AGGRESSIVE currently reverted to False)
    _p_conf = 0.5 + config.SHARPEN_K * (0.75 - 0.5)
    check("sharpen math: K>1 pushes confident answers outward", _p_conf > 0.75)
    check("sharpen: 50/50 stays 50/50",
          abs((0.5 + config.SHARPEN_K * (0.5 - 0.5)) - 0.5) < 1e-9)

    # second bot: hedge is never MORE extreme than bot 1 (identity when
    # AGGRESSIVE is off, un-sharpened toward calibrated when on).
    import second_bot as _b2
    _ch = {a["market_id"]: a["p"] for a in _b2.challenger_answers(
        [{"market_id": "1", "category": "result", "p": 0.90}])}
    check("second bot: hedge never more extreme than bot 1",
          abs(_ch["1"] - 0.5) <= 0.40 + 1e-9, f"{_ch['1']}")
    check("second bot: dormant without PC_SP_API_KEY_2",
          _b2.run([]).get("disabled") is True
          and _b2.compare().get("disabled") is True)

    # knockout handlers: new question types classify (not unclassified)
    import props_engine as _pe0
    _koctx = {"home": "Brazil", "away": "France",
              "p3": {"home": .4, "draw": .3, "away": .3}, "s": 0.52,
              "lams": (1.5, 1.2), "p_home_advance": .5, "p_away_advance": .5,
              "player_lookup": None, "lineup_check": None, "ref_mult": None,
              "crowd": None, "question_raw": ""}
    for _q, _want in [
            ("Will at least one goal be scored in each half in regulation "
             "(90 minutes + stoppage time)?", "goals_each_half"),
            ("Will Brazil win in regulation (90 minutes + stoppage time)?",
             "result"),
            ("Will the total number of goals be an odd number?", "goals_parity"),
            ("Will the match be decided by exactly one goal?", "margin_one")]:
        _r = _pe0.classify_and_answer(_q, _koctx)
        check(f"knockout classifies: {_want}", _r["category"] == _want,
              f"got {_r['category']}")

    # lineup edge: a confirmed-benched featured player gets shaded; a
    # starter / unconfirmed lineup leaves the prop untouched.
    from agents.lineup import name_matches as _nm
    check("lineup: surname/diacritic name match",
          _nm("Luis Díaz", "Luis Fernando Diaz Marulanda")
          and not _nm("Messi", "Diogo Costa"))
    import props_engine as _pe
    check("lineup factor: benched -> 0.30",
          _pe._lineup_factor("Star", {"lineup_check": lambda n: False})
          == _pe.LINEUP_BENCH_FACTOR)
    check("lineup factor: starting/unknown -> 1.0",
          _pe._lineup_factor("Star", {"lineup_check": lambda n: True}) == 1.0
          and _pe._lineup_factor("Star", {"lineup_check": lambda n: None}) == 1.0
          and _pe._lineup_factor("Star", {}) == 1.0)
    # end-to-end: same player prop is lower when confirmed benched
    _ctx = {"home": "A", "away": "B", "p3": {"home": .4, "draw": .3, "away": .3},
            "s": 0.5, "lams": (1.3, 1.2),
            "p_home_advance": .5, "p_away_advance": .5,
            "player_lookup": lambda n: {"name": n, "games": 30, "g_pg": 0.6,
                                        "a_pg": 0.2, "sog_pg": 1.0,
                                        "citizenship": "A"},
            "question_raw": "Will Star score or assist a goal?"}
    _p_start = _pe.classify_and_answer(
        "Will Star score or assist a goal?",
        {**_ctx, "lineup_check": lambda n: True})["p"]
    _p_bench = _pe.classify_and_answer(
        "Will Star score or assist a goal?",
        {**_ctx, "lineup_check": lambda n: False})["p"]
    check("lineup: benched featured player prop < starting", _p_bench < _p_start,
          f"start={_p_start} bench={_p_bench}")

    # knockout question types (extra time / penalty shootout)
    _ko_ctx = {"home": "Brazil", "away": "Argentina",
               "p3": {"home": 0.45, "draw": 0.28, "away": 0.27},
               "s": 0.55, "lams": (1.4, 1.2),
               "p_home_advance": 0.59, "p_away_advance": 0.41,
               "player_lookup": None, "lineup_check": None,
               "ref_mult": None, "crowd": None, "question_raw": ""}
    # check model_p (raw logic), which AGGRESSIVE sharpening leaves untouched
    _et = _pe.classify_and_answer("Will the match go to extra time?", _ko_ctx)
    check("knockout: extra-time question maps to draw prob",
          _et["category"] == "et_extra_time"
          and abs(_et["model_p"] - 0.28) < 0.05,
          f"model_p={_et['model_p']} cat={_et['category']}")
    _pen = _pe.classify_and_answer(
        "Will the match be decided by a penalty shootout?", _ko_ctx)
    check("knockout: penalty-shootout question < draw prob",
          _pen["category"] == "et_penalties"
          and _pen["model_p"] < _et["model_p"],
          f"model_p={_pen['model_p']} cat={_pen['category']}")
    _adv = _pe.classify_and_answer("Will Brazil advance to the Round of 16?", _ko_ctx)
    check("knockout: advance question uses p_home_advance",
          _adv["category"] == "advance"
          and abs(_adv["model_p"] - 0.59) < 0.05,
          f"model_p={_adv['model_p']} cat={_adv['category']}")

    # edge-research: in-sample crowd bias must clear a temporal holdout before
    # it is ever actionable (guards against overfitting, per the player_sot case)
    import edge_research as _er
    _bt = _er.backtest_debias()
    check("edge-research: debias gated by out-of-sample backtest",
          isinstance(_bt.get("oos_improvement"), float)
          and "champ_brier" in _bt)
    _mine = _er.mine()
    check("edge-research: findings ranked + significance flagged",
          all("significant" in f and "gap" in f for f in _mine["findings"]))


def live_tests():
    print("\n--- live source smoke tests (network) ---")
    elo = elo_scraper.get_ratings()
    check("eloratings.net reachable & parsed", len(elo) >= 100,
          f"{len(elo)} teams")
    if elo:
        b = elo.get("Brazil")
        check("Brazil Elo plausible", b is not None and 1700 < b < 2300,
              f"Brazil={b}")
    matches = schedule_scraper.fetch_matches(
        config.TOURNAMENT_START, config.GROUP_STAGE_END)
    check("ESPN schedule reachable", len(matches) >= 50,
          f"{len(matches)} group-window matches")
    if matches:
        with_odds = [m for m in matches if m["odds"]]
        check("ESPN includes odds for some matches", len(with_odds) > 0,
              f"{len(with_odds)} matches have odds")


def live_props_tests():
    """Every open platform question must classify cleanly and sanely."""
    print("\n--- live platform question coverage (network) ---")
    import main as mainmod
    from scrapers import platform_scraper
    banners = []
    elo = elo_scraper.get_ratings()
    blocks = mainmod.build_platform_answers(elo, banners)
    n_q = sum(len(b["answers"]) for b in blocks)
    check("platform answers built for all matches",
          len(blocks) >= 1 and n_q >= 10 * len(blocks) - 2,
          f"{len(blocks)} matches, {n_q} questions")
    bad_p = [a for b in blocks for a in b["answers"]
             if not 0.03 <= a["p"] <= 0.97]
    check("all probabilities within [3%, 97%]", not bad_p,
          f"{len(bad_p)} out of range")
    unclass = [a["question"] for b in blocks for a in b["answers"]
               if a["category"] == "unclassified"]
    check("ZERO unclassified questions", not unclass,
          "; ".join(unclass)[:120])
    wild = [a for b in blocks for a in b["answers"]
            if a.get("crowd") is not None and abs(a["p"] - a["crowd"]) > 0.35]
    check("no answer >35pp from the crowd", not wild,
          "; ".join(f"{a['question'][:40]} ours={a['p']:.0%} "
                    f"crowd={a['crowd']:.0%}" for a in wild)[:200])
    if blocks:
        b = blocks[0]
        pm_id = next((pm["id"] for pm in platform_scraper.lobby_matches()
                      if pm["name"] == b["name"]), None)
        if pm_id:
            mks = platform_scraper.markets_for_match(pm_id)
            prio = {m["id"]: int(m["raw"].get("priority") or 0) for m in mks}
            order = [prio.get(a["market_id"], 0) for a in b["answers"]]
            check("email order == platform priority order",
                  order == sorted(order), str(order))


def email_test():
    print("\n--- email test ---")
    m = {"id": "demo", "home": "Mexico", "away": "South Africa",
         "stage": "group",
         "utc_datetime": datetime(2026, 6, 11, 19, tzinfo=timezone.utc),
         "odds": {"home": 1.45, "draw": 4.4, "away": 7.5, "provider": "test"},
         "venue": "Estadio Banorte", "completed": False, "status": "pre"}
    pred = engine.predict_match(m, SAMPLE_ELO)
    html = email_sender.compose_daily([(m, pred)],
                                      ["This is a TEST email."], None)
    ok = email_sender.send_email("⚽ Probability Cup - TEST EMAIL", html)
    check("test email sent (check your inbox)", ok,
          "set PC_GMAIL_ADDRESS / PC_GMAIL_APP_PASSWORD if this failed")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--email", action="store_true",
                    help="send a real test email")
    ap.add_argument("--offline", action="store_true",
                    help="skip network smoke tests")
    args = ap.parse_args()

    offline_tests()
    if not args.offline:
        live_tests()
        live_props_tests()
    if args.email:
        email_test()

    print(f"\n{'ALL CHECKS PASSED' if not failures else f'{len(failures)} FAILURES: {failures}'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
