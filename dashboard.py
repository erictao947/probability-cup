"""Live dashboard generator.

Reads the agent system's output files and writes a single self-contained
dashboard.html: leaderboard standing, recent edge vs crowd, per-agent trust,
per-category edge, champion-challenger status, coverage %, and agent health.
The cron regenerates it each run, so it is always current. No external deps.

Run:  python3 dashboard.py   ->  dashboard.html
"""

import csv
import logging

import config
from agents.base import (PERF_DIR, RESEARCH_DIR, SHADOW_DIR, STATUS_DIR,
                         now_iso, read_json)

log = logging.getLogger("dashboard")

OUT = config.BASE_DIR / "dashboard.html"


def _leaderboard_latest() -> dict:
    f = config.DATA_DIR / "leaderboard_history.csv"
    if not f.exists():
        return {}
    try:
        rows = list(csv.DictReader(open(f, encoding="utf-8")))
        return rows[-1] if rows else {}
    except OSError:
        return {}


def _recent_perf() -> dict:
    try:
        import props_tracker
        return props_tracker.performance()
    except Exception:  # noqa: BLE001
        return {}


def _cell(v, good_high=True, neutral=False):
    if v is None:
        return '<td class="muted">-</td>'
    if neutral:
        return f"<td>{v}</td>"
    try:
        fv = float(v)
    except (ValueError, TypeError):
        return f"<td>{v}</td>"
    cls = "pos" if (fv > 0) == good_high else "neg"
    if abs(fv) < 1e-9:
        cls = "muted"
    return f'<td class="{cls}">{v}</td>'


def build() -> str:
    by_agent = (read_json(PERF_DIR / "by_agent.json", {}) or {}).get("agents", {})
    by_cat = (read_json(PERF_DIR / "by_category.json", {}) or {}).get("categories", {})
    cc = read_json(SHADOW_DIR / "challenger_scores.json", {}) or {}
    bias = read_json(RESEARCH_DIR / "crowd_bias.json", {}) or {}
    cov = (read_json(STATUS_DIR / "coverage.json", {}) or {}).get("data", {}) \
        if (STATUS_DIR / "coverage.json").exists() else {}
    health = read_json(STATUS_DIR / "health.json", {}) or {}
    lb = _leaderboard_latest()
    perf = _recent_perf()
    rec = perf.get("recent", {})

    rows_agent = "".join(
        f"<tr><td>{a}</td><td>{s.get('n')}</td>"
        f"{_cell(s.get('brier_ours'), good_high=False)}"
        f"{_cell(s.get('brier_crowd'), good_high=False)}"
        f"{_cell(s.get('edge_total_pts'))}"
        f"{_cell(s.get('trust'), neutral=True)}</tr>"
        for a, s in sorted(by_agent.items(),
                           key=lambda kv: -(kv[1].get('edge_total_pts') or 0)))

    rows_cat = "".join(
        f"<tr><td>{c}</td><td>{s.get('n')}</td>"
        f"{_cell(s.get('edge_total_pts'))}</tr>"
        for c, s in sorted(by_cat.items(),
                           key=lambda kv: (kv[1].get('edge_total_pts') or 0)))

    rows_cc = "".join(
        f"<tr><td>{n}</td><td>{t.get('n')}</td>"
        f"{_cell(t.get('mean_improve'))}"
        f"<td>{t.get('p')}</td>"
        f"<td>{'YES' if t.get('promotable') else 'no'}</td></tr>"
        for n, t in (cc.get("results") or {}).items())

    health_rows = "".join(
        f"<tr><td>{a}</td><td>{'FALLBACK' if s.get('fallback') else 'ok'}</td>"
        f"<td class='muted'>{s.get('reason') or ''}</td></tr>"
        for a, s in (health.get("agents") or {}).items())

    return f"""<!doctype html><meta charset=utf-8>
<title>Probability Cup — bot dashboard</title>
<style>
 body{{font:14px -apple-system,Segoe UI,Roboto,sans-serif;margin:24px;color:#1a1a1a;background:#fafafa}}
 h1{{font-size:20px}} h2{{font-size:15px;margin-top:28px;border-bottom:1px solid #ddd;padding-bottom:4px}}
 table{{border-collapse:collapse;margin-top:8px;width:100%;max-width:760px}}
 th,td{{text-align:left;padding:4px 10px;border-bottom:1px solid #eee}}
 th{{color:#666;font-weight:600}}
 .pos{{color:#0a7d28;font-weight:600}} .neg{{color:#c0392b;font-weight:600}} .muted{{color:#999}}
 .cards{{display:flex;gap:16px;flex-wrap:wrap}}
 .card{{background:#fff;border:1px solid #e3e3e3;border-radius:8px;padding:12px 16px;min-width:150px}}
 .big{{font-size:22px;font-weight:700}} .lbl{{color:#777;font-size:12px}}
</style>
<h1>Probability Cup — bot <code>erictao</code></h1>
<div class=lbl>generated {now_iso()}</div>
<div class=cards>
 <div class=card><div class=lbl>leaderboard rank</div><div class=big>{lb.get('rank','-')}</div>
   <div class=lbl>of {lb.get('field','?')} · {lb.get('score','-')} pts</div></div>
 <div class=card><div class=lbl>recent edge vs crowd</div>
   <div class="big {'pos' if (rec.get('est_points_vs_crowd') or 0)>0 else 'neg'}">
   {rec.get('est_points_vs_crowd','-')} pts</div>
   <div class=lbl>since {rec.get('since','-')} · n={rec.get('n','-')}</div></div>
 <div class=card><div class=lbl>coverage</div><div class=big>{cov.get('coverage_pct','-')}%</div>
   <div class=lbl>{cov.get('missing_n','-')} unanswered open</div></div>
 <div class=card><div class=lbl>system health</div>
   <div class="big {'pos' if health.get('ok') else 'neg'}">{'OK' if health.get('ok') else 'CHECK'}</div></div>
</div>

<h2>Per-agent edge (realised Brier vs crowd)</h2>
<table><tr><th>agent</th><th>n</th><th>ours</th><th>crowd</th><th>edge (pts)</th><th>trust</th></tr>
{rows_agent or '<tr><td class=muted colspan=6>no settled data yet</td></tr>'}</table>

<h2>Per-category edge (worst first)</h2>
<table><tr><th>category</th><th>n</th><th>edge (pts)</th></tr>
{rows_cat or '<tr><td class=muted colspan=3>none</td></tr>'}</table>

<h2>Champion-challenger (shadow, gated promotion)</h2>
<table><tr><th>challenger</th><th>n</th><th>mean improve</th><th>p</th><th>promotable</th></tr>
{rows_cc or '<tr><td class=muted colspan=5>no challengers scored</td></tr>'}</table>

<h2>Crowd-bias research (report-only; gated by holdout)</h2>
<table><tr><th>category</th><th>n</th><th>crowd</th><th>realised</th><th>gap</th><th>significant</th></tr>
{"".join(f"<tr><td>{f['category']}</td><td>{f['n']}</td><td>{f['mean_crowd']}</td>"
         f"<td>{f['realised_yes']}</td>{_cell(f['gap'])}"
         f"<td>{'YES' if f['significant'] else 'no'}</td></tr>"
         for f in (bias.get('findings') or [])) or '<tr><td class=muted colspan=6>none</td></tr>'}</table>

<h2>Agent health (last run)</h2>
<table><tr><th>agent</th><th>status</th><th>note</th></tr>
{health_rows or '<tr><td class=muted colspan=3>no health yet</td></tr>'}</table>
"""


def write() -> str:
    html = build()
    tmp = OUT.with_suffix(".html.tmp")
    tmp.write_text(html, encoding="utf-8")
    tmp.replace(OUT)
    log.info("dashboard written: %s", OUT)
    return str(OUT)


if __name__ == "__main__":
    print(write())
