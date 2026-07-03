"""Daily orchestrator. Safe to run any number of times per day (idempotent).

Flow:
  1. Settle results for past predictions (always runs; harmless to repeat).
  2. Refresh Elo ratings (cached 6h; snapshots feed the form term).
  3. During the group stage: joint Monte Carlo over all 12 groups
     (best-third rules) -> advance probabilities, eliminations, and
     final-round motivation detection.
  4. Predict every match in the next LOOKAHEAD_DAYS days.
  5. Email once per day (sent_log.json guards double-sends; a re-run after
     kickoff-time odds moves can force a resend with --force).
  6. Mondays: weekly performance + weight-optimization email.

Run:  python3 main.py [--force] [--no-email]
"""

import argparse
import json
import logging
import sys
from datetime import date, datetime, timezone

import config
import email_sender
import prediction_engine as engine
import props_engine
import props_tracker
import results_tracker
import safety_checks
import weight_optimizer
from scrapers import (elo_scraper, platform_scraper, results_scraper,
                      schedule_scraper)
from scrapers.team_names import normalize, same_team

log = logging.getLogger("main")


def setup_logging():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
        handlers=[
            logging.StreamHandler(),
            logging.FileHandler(config.LOG_DIR / "daily.log",
                                encoding="utf-8"),
        ])


# ----------------------------------------------------------- idempotency

EMAILED_ANSWERS = config.DATA_DIR / "emailed_answers.json"


def load_emailed_answers() -> dict:
    """{market_id: last p we emailed} — drives change-highlighting."""
    if EMAILED_ANSWERS.exists():
        try:
            return json.loads(EMAILED_ANSWERS.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            log.error("emailed_answers.json corrupt; recreating")
    return {}


def save_emailed_answers(d: dict):
    tmp = EMAILED_ANSWERS.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    tmp.replace(EMAILED_ANSWERS)


def load_sent_log() -> dict:
    if config.SENT_LOG.exists():
        try:
            return json.loads(config.SENT_LOG.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            log.error("sent_log.json corrupt; recreating")
    return {}


def mark_sent(sent: dict, key: str):
    sent[key] = datetime.now(timezone.utc).isoformat()
    tmp = config.SENT_LOG.with_suffix(".tmp")
    tmp.write_text(json.dumps(sent, indent=1), encoding="utf-8")
    tmp.replace(config.SENT_LOG)


# ----------------------------------------------------------- group inference

def infer_groups(group_matches: list) -> dict:
    """Cluster teams into groups from who-plays-whom (each group of 4 is a
    closed clique in the group stage)."""
    parent = {}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for m in group_matches:
        union(normalize(m["home"]), normalize(m["away"]))

    clusters = {}
    for t in parent:
        clusters.setdefault(find(t), []).append(t)
    groups = {}
    for i, (_, teams) in enumerate(sorted(clusters.items())):
        if len(teams) == 4:
            groups[chr(ord("A") + i)] = sorted(teams)
        else:
            log.warning("group inference found a cluster of %d teams: %s "
                        "(schedule incomplete?)", len(teams), teams)
    return groups


# --------------------------------------------------- platform questions

def build_platform_answers(elo: dict, banners: list) -> list:
    """Answer all 10 questions for every open platform match.

    Returns [{name, deadline_utc, answers: [{question, p, crowd, category,
    flag, market_id}]}] for the email, and logs everything to props_log.
    """
    from datetime import date as _d, timedelta as _td
    blocks = []
    try:
        pms = platform_scraper.lobby_matches()
    except Exception:  # noqa: BLE001
        log.exception("platform lobby fetch failed")
        pms = []
    if not pms:
        banners.append("SportsPredict platform API returned no matches — "
                       "answer questions manually from the W/D/L table")
        return blocks

    espn = schedule_scraper.fetch_matches(_d.today() - _td(days=1),
                                          _d.today() + _td(days=5))
    # refresh confirmed-lineup signal once (fresh, ~T-75m latency edge); a
    # featured player confirmed OUT shades their prop downstream. Degrades to
    # "no signal" so a scrape miss never changes an answer.
    try:
        from agents.lineup import LineupAgent, is_starting
        lineup_sig = LineupAgent().run({"matches": espn})
    except Exception:  # noqa: BLE001
        log.exception("lineup signal failed (non-fatal)")
        lineup_sig, is_starting = None, lambda *a, **k: None
    # refresh referee signal (learned per-ref cards/fouls tendency, shrunk +
    # gated); a high/low-card ref tilts the cards/fouls models. Degrades to 1.0.
    try:
        from agents.referee import RefereeAgent, ref_mult
        referee_sig = RefereeAgent().run({"matches": espn})
    except Exception:  # noqa: BLE001
        log.exception("referee signal failed (non-fatal)")
        referee_sig, ref_mult = None, lambda *a, **k: 1.0
    for pm in pms:
        em = next((m for m in espn
                   if same_team(m["home"], pm["home"])
                   and same_team(m["away"], pm["away"])), None)
        flipped = False
        if em is None:  # platform may list home/away opposite to ESPN
            em = next((m for m in espn
                       if same_team(m["home"], pm["away"])
                       and same_team(m["away"], pm["home"])), None)
            flipped = em is not None
        if em is None:
            banners.append(f"platform match {pm['name']} not found on ESPN "
                           "— answered from Elo only")
            em = {"id": "", "home": pm["home"], "away": pm["away"],
                  "stage": "group", "utc_datetime": None, "odds": None,
                  "venue": "", "completed": False, "status": "pre"}
        pred = engine.predict_match(em, elo)
        p3 = pred["p"]
        adv_h, adv_a = pred["p_home_advance"], pred["p_away_advance"]
        if flipped:
            p3 = {"home": p3["away"], "draw": p3["draw"], "away": p3["home"]}
            adv_h, adv_a = adv_a, adv_h
        eh = elo.get(normalize(pm["home"]), 1500)
        ea = elo.get(normalize(pm["away"]), 1500)
        s = engine.elo_expected(eh - ea + engine.home_advantage(pm["home"])
                                - engine.home_advantage(pm["away"]))
        from scrapers import player_scraper
        ctx = {"home": pm["home"], "away": pm["away"], "p3": p3, "s": s,
               "lams": props_engine.fit_goal_lambdas(p3),
               "p_home_advance": adv_h, "p_away_advance": adv_a,
               "player_lookup": player_scraper.lookup,
               "lineup_check": ((lambda nm, eid=em.get("id"):
                                 is_starting(lineup_sig, eid, nm))
                                if em.get("id") else None),
               "ref_mult": ((lambda stat, eid=em.get("id"):
                             ref_mult(referee_sig, eid, stat))
                            if em.get("id") else None)}
        # markets are required to answer; crowd is optional (model-only if it
        # fails). NEVER skip a match because the crowd fetch errored — that
        # silently drops 10 answerable questions (lost leaderboard entries).
        try:
            markets = platform_scraper.markets_for_match(pm["id"])
        except Exception:  # noqa: BLE001
            log.exception("markets fetch failed for %s — retry next run",
                          pm["name"])
            markets = []
        if not markets:
            banners.append(f"no markets for {pm['name']} this run — will "
                           "retry; coverage force-fill guards the deadline")
            continue
        try:
            crowd = platform_scraper.crowd_averages(pm["id"])
        except Exception:  # noqa: BLE001
            log.exception("crowd fetch failed for %s — answering model-only",
                          pm["name"])
            crowd = {}
        prev = load_emailed_answers()
        answers = []
        # platform displays markets ordered by their priority field
        def _prio(mk):
            try:
                return int(mk["raw"].get("priority") or 0)
            except (TypeError, ValueError):
                return 0
        markets.sort(key=_prio)
        for mk in markets:
            if mk.get("status") not in (None, "open"):
                continue
            ctx["crowd"] = crowd.get(mk["id"])
            ctx["question_raw"] = mk["question"]
            a = props_engine.classify_and_answer(mk["question"], ctx)
            answers.append({"market_id": mk["id"], "question": mk["question"],
                            "category": a["category"], "p": a["p"],
                            "model_p": a.get("model_p"),
                            "crowd": ctx["crowd"], "flag": a["flag"],
                            "basis": a["basis"],
                            "prev_p": prev.get(mk["id"])})
        if answers:
            props_tracker.log_answers(pm["name"], answers)
            # market closing_date == kickoff == submission deadline
            deadline = (markets[0].get("closing_date")
                        or pm.get("opening_time"))
            blocks.append({"name": pm["name"],
                           "home": pm["home"], "away": pm["away"],
                           "deadline": deadline,
                           "answers": answers})
    return blocks


# ------------------------------------------------------------------- run

def run(force: bool = False, no_email: bool = False) -> int:
    today = date.today()
    sent = load_sent_log()
    state = safety_checks.load_state()
    banners = []

    # 1. settle past results
    completed = results_scraper.recent_results()
    n_settled = results_tracker.settle_results(completed)
    if n_settled:
        log.info("settled %d results", n_settled)
    for m in completed:  # knockout losers are eliminated
        if m["stage"] in ("knockout", "final") and \
                m["home_score"] is not None and \
                m["home_score"] != m["away_score"]:
            loser = m["away"] if m["home_score"] > m["away_score"] else m["home"]
            safety_checks.record_knockout_loser(state, loser)

    # 2. ratings
    elo = elo_scraper.get_ratings()
    if not elo:
        banners.append("Elo ratings unavailable from ALL sources — "
                       "predictions are market-only today")
    age = elo_scraper.data_age_days()
    if 0 < age > config.ELO_STALE_DAYS and age != 999:
        banners.append(f"Elo data is {age} days old")

    # 3. group-stage simulation context
    group_advance = None
    all_group, played_group, remaining_group = [], [], []
    if today <= config.GROUP_STAGE_END:
        all_group = [m for m in schedule_scraper.fetch_matches(
            config.TOURNAMENT_START, config.GROUP_STAGE_END)
            if m["stage"] == "group"]
        played_group = [m for m in all_group if m["completed"]
                        and m["home_score"] is not None]
        remaining_group = [m for m in all_group if not m["completed"]]
        groups = infer_groups(all_group)
        if len(groups) == 12 and elo:
            group_advance = engine.simulate_groups(
                groups, played_group, remaining_group, elo)
            safety_checks.sync_group_sim(state, group_advance)
        elif all_group:
            banners.append(f"group inference incomplete "
                           f"({len(groups)}/12 groups) — skipping group sim")
    else:
        groups = {}

    # 4. predictions for upcoming matches
    upcoming = schedule_scraper.upcoming()
    if not upcoming and not all_group:
        banners.append("Schedule fetch FAILED — no matches retrieved; "
                       "check network / espn.com and re-run")
    preds = []
    for m in sorted(upcoming, key=lambda x: x["utc_datetime"]):
        motivation = None
        if m["stage"] == "group" and groups and elo:
            motivation = engine.detect_motivation(
                m, groups, played_group, remaining_group, elo)
        pred = engine.predict_match(m, elo, motivation)
        issues = safety_checks.validate_prediction(m, pred, state)
        pred["warnings"].extend(issues)
        if any(i.startswith("CRITICAL") for i in issues):
            banners.append(f"CRITICAL issue on {m['home']} vs {m['away']} — "
                           "verify before submitting")
        results_tracker.log_prediction(m, pred)
        preds.append((m, pred))

    safety_checks.save_state(state)

    # 4a-2. refresh real per-team match stats (corners/cards/fouls/SOT) from
    # completed matches — feeds team-specific stat models (live, no lookahead)
    try:
        from scrapers import matchstats_scraper
        matchstats_scraper.update()
    except Exception:  # noqa: BLE001 — never block predictions
        log.exception("match-stats update failed (non-fatal)")

    # 4b. answer EVERY open platform question (the actual contest entries)
    platform_blocks = build_platform_answers(elo, banners)

    # 4b-1. COVERAGE FORCE-FILL: cross-check our answers against every open
    # market on the platform; answer any we missed (whole-match scrape error,
    # a market that appeared mid-run) with the crowd value, else 0.5. A
    # submitted question scores relative to the crowd; an unsubmitted one is a
    # lost entry. Coverage is priority one — never leave an open question blank.
    try:
        answered = {a["market_id"] for blk in platform_blocks
                    for a in blk["answers"]}
        forced = []
        for pm in platform_scraper.lobby_matches():
            try:
                fcrowd = platform_scraper.crowd_averages(pm["id"])
            except Exception:  # noqa: BLE001
                fcrowd = {}
            for mk in platform_scraper.markets_for_match(pm["id"]):
                if mk.get("status") not in (None, "open"):
                    continue
                mid = mk.get("id")
                if not mid or mid in answered:
                    continue
                c = fcrowd.get(mid)
                forced.append({"market_id": mid, "question": mk.get("question", ""),
                               "category": "forcefill", "p": c if c is not None
                               else 0.5, "model_p": None, "crowd": c,
                               "flag": True, "basis": "coverage force-fill"})
                answered.add(mid)
        if forced:
            log.warning("coverage force-fill: %d open markets were unanswered "
                        "— filled with crowd/0.5", len(forced))
            props_tracker.log_answers("force-fill", forced)
            platform_blocks.append({"name": "coverage force-fill", "home": "",
                                    "away": "", "deadline": None,
                                    "answers": forced})
    except Exception:  # noqa: BLE001 — force-fill must never block submission
        log.exception("coverage force-fill failed (non-fatal)")

    # 4b-2. AUTO-SUBMIT through the official bot API (bot: erictao-engine).
    # Submit SOONEST-CLOSING matches first: PATCHes are spaced 1.1s apart, so a
    # slow run (e.g. after aggressive mode changes every value) can otherwise let
    # imminent markets close mid-run. Deadline-order protects knockout coverage.
    try:
        from scrapers import platform_submitter
        platform_blocks.sort(key=lambda b: b.get("deadline") or "9999")
        all_answers = [a for blk in platform_blocks for a in blk["answers"]]
        sub = platform_submitter.submit_all(all_answers)
        if sub.get("disabled"):
            banners.append("Bot auto-submission DISABLED — PC_SP_API_KEY "
                           "not set in environment")
        elif sub.get("failed"):
            banners.append(f"Bot submission: {sub['failed']} of "
                           f"{len(all_answers)} predictions FAILED — "
                           "check logs/daily.log")
        else:
            banners.append(f"✅ Bot 'erictao-engine' auto-submitted: "
                           f"{sub.get('submitted', 0)} new, "
                           f"{sub.get('updated', 0)} updated, "
                           f"{sub.get('skipped', 0)} already current — "
                           "no manual entry needed for the bot entry")
    except Exception:  # noqa: BLE001 — submission must never block the email
        log.exception("bot submission failed (non-fatal)")
        banners.append("Bot submission errored — check logs/daily.log")

    # 4b-3. SECOND BOT (live A/B challenger). Dormant unless PC_SP_API_KEY_2 is
    # set. Submits a challenger config under its OWN identity so we can compare
    # real platform Brier and promote winners to the champion. Never touches
    # bot 1's key/mirror/data; fully wrapped so it can never block bot 1.
    try:
        import second_bot
        b2 = second_bot.run(all_answers)
        if not b2.get("disabled"):
            log.info("bot2 challenger: %d new, %d updated, %d failed "
                     "(%d tilted)", b2.get("submitted", 0), b2.get("updated", 0),
                     b2.get("failed", 0), b2.get("challenger_tilted", 0))
            cmp = second_bot.compare()
            if cmp.get("n"):
                log.info("A/B: champion=%.4f challenger=%.4f winner=%s n=%d "
                         "p=%s promote=%s", cmp["champion_brier"],
                         cmp["challenger_brier"], cmp["winner"], cmp["n"],
                         cmp["p"], cmp["promote_to_champion"])
                if cmp.get("promote_to_champion"):
                    banners.append("A/B: challenger BEATS champion with "
                                   "significance — review for promotion")
    except Exception:  # noqa: BLE001 — second bot must never block bot 1
        log.exception("second bot failed (non-fatal)")

    # 4c. settle platform questions (authoritative /results endpoint,
    # lobby polling as backup) and LEARN: re-tune per-category crowd
    # weights from realized Brier vs the crowd
    try:
        n_props = props_tracker.settle_from_results_api()
        n_props += props_tracker.settle_from_platform(
            [pm["id"] for pm in platform_scraper.lobby_matches()])
        if n_props:
            log.info("settled %d platform questions", n_props)
        # LEARN from settled results: fit calibration, optimize blend weights
        import calibration
        calibration.fit()
        for c in props_tracker.optimize_blends():
            log.info("LEARNED: %s", c)
        perf = props_tracker.performance()
        if perf.get("n"):
            log.info("performance: n=%d ours=%.4f crowd=%s est_points=%+.1f",
                     perf["n"], perf["ours"], perf["crowd"],
                     perf["est_points_vs_crowd"])
            rec = perf.get("recent")
            if rec and rec.get("n"):
                log.info("performance (recent since %s): n=%d ours=%s "
                         "crowd=%s est_points=%+.1f", rec.get("since"),
                         rec["n"], rec["ours"], rec["crowd"],
                         rec["est_points_vs_crowd"])
    except Exception:  # noqa: BLE001 — settlement must never block predictions
        log.exception("props settlement/tuning failed (non-fatal)")

    # 4d. track our leaderboard standing + pace to top-50 (autonomous, logged)
    try:
        import leaderboard_tracker
        lb = leaderboard_tracker.track()
        if lb and lb.get("best"):
            b = lb["best"]
            banners.append(
                f"Leaderboard: best entry rank {b['rank']} ({b['score']} pts); "
                f"top-50 needs {lb['cutoffs'].get(50, '?')}, "
                f"gap {lb.get('gap_to_top50')}")
    except Exception:  # noqa: BLE001 — tracking never blocks the run
        log.exception("leaderboard tracking failed (non-fatal)")

    # 4e. SHADOW agent orchestrator: runs the specialist roster (signals,
    # per-agent Brier attribution, champion-challenger, coverage, red-team)
    # alongside the live bot. It NEVER submits; the live path above is
    # unchanged. Wrapped so it can never block or break submission.
    try:
        import orchestrator
        all_answers = [a for blk in platform_blocks for a in blk["answers"]]
        h = orchestrator.run_shadow(answers=all_answers)
        if not h.get("ok", True):
            banners.append("Shadow orchestrator flagged an issue — "
                           "check status/health.json")
    except Exception:  # noqa: BLE001 — shadow layer must never block the bot
        log.exception("shadow orchestrator failed (non-fatal)")

    # 5. ONE daily email; changed numbers are highlighted inside it.
    # The only exception: a never-emailed question that CLOSES before the
    # next daily email would otherwise be missed entirely -> urgent
    # supplement. Updated numbers for already-emailed questions never
    # trigger extra emails (they show highlighted in the next daily one).
    daily_key = f"daily-{today.isoformat()}"
    emailed = load_emailed_answers()
    if no_email:
        log.info("--no-email: skipping send")
    elif daily_key in sent and not force:
        from datetime import timedelta
        next_daily_utc = datetime.now(timezone.utc) + timedelta(hours=22)
        urgent_blocks = []
        for blk in platform_blocks:
            dl = email_sender._parse_iso(blk.get("deadline"))
            kept = [a for a in blk["answers"]
                    if a["market_id"] not in emailed]
            if kept and dl and dl < next_daily_utc:
                urgent_blocks.append({**blk, "answers": kept})
        n_urgent = sum(len(b["answers"]) for b in urgent_blocks)
        if n_urgent:
            log.info("%d never-emailed questions close before the next "
                     "daily email; sending urgent supplement", n_urgent)
            html = email_sender.compose_daily(
                [], [f"URGENT: {n_urgent} new questions close before "
                     "tomorrow's email — answers below"], None,
                urgent_blocks)
            if email_sender.send_email(
                    f"⚽ Probability Cup - URGENT: {n_urgent} new questions "
                    f"close soon", html):
                for b in urgent_blocks:
                    for a in b["answers"]:
                        emailed[a["market_id"]] = a["p"]
                save_emailed_answers(emailed)
                mark_sent(sent, "supplement-" + datetime.now(
                    timezone.utc).strftime("%Y%m%dT%H%M"))
        else:
            n_changed = sum(
                1 for blk in platform_blocks for a in blk["answers"]
                if a.get("prev_p") is not None
                and abs(a["p"] - a["prev_p"]) >= 0.02)
            log.info("daily email already sent; %d numbers changed since "
                     "(will be highlighted in tomorrow's email)", n_changed)
    else:
        subject = (f"⚽ Probability Cup - Predictions for "
                   f"{today.strftime('%a %b %d')}")
        html = email_sender.compose_daily(preds, banners, group_advance,
                                          platform_blocks)
        if email_sender.send_email(subject, html):
            for blk in platform_blocks:
                for a in blk["answers"]:
                    emailed[a["market_id"]] = a["p"]
            save_emailed_answers(emailed)
            mark_sent(sent, daily_key)

    # 6. weekly email
    week_key = f"weekly-{today.isocalendar()[0]}-{today.isocalendar()[1]}"
    if (today.weekday() == config.WEEKLY_EMAIL_WEEKDAY
            and week_key not in sent and not no_email):
        report = results_tracker.performance_report()
        winfo = weight_optimizer.suggest_weights()
        calib_note = weight_optimizer.calibration_advice(report)
        html = email_sender.compose_weekly(report, winfo, calib_note,
                                           props_tracker.performance())
        if email_sender.send_email(
                f"📊 Probability Cup - Weekly Performance "
                f"({today.strftime('%b %d')})", html):
            mark_sent(sent, week_key)

    log.info("run complete: %d predictions, %d banners",
             len(preds), len(banners))
    return 0


def main():
    setup_logging()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--force", action="store_true",
                    help="resend today's email even if already sent")
    ap.add_argument("--no-email", action="store_true",
                    help="run everything except sending")
    args = ap.parse_args()
    try:
        sys.exit(run(force=args.force, no_email=args.no_email))
    except Exception:  # noqa: BLE001 — last-ditch: log, never lose the trace
        log.exception("UNHANDLED ERROR in daily run")
        sys.exit(1)


if __name__ == "__main__":
    main()
