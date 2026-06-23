"""HTML email via Gmail SMTP (SSL, port 465). Mobile-friendly single-column
tables, inline styles only (no CSS classes — most mail clients strip them).
"""

import logging
import smtplib
import ssl
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import config

log = logging.getLogger("email")

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - py<3.9 unsupported anyway
    ZoneInfo = None


def local_tz():
    if config.TIMEZONE and ZoneInfo:
        try:
            return ZoneInfo(config.TIMEZONE)
        except Exception:  # noqa: BLE001
            log.warning("bad PC_TIMEZONE %r; using system local", config.TIMEZONE)
    return datetime.now().astimezone().tzinfo


def fmt_local(dt_utc: datetime) -> str:
    if dt_utc is None:
        return "?"
    return dt_utc.astimezone(local_tz()).strftime("%a %b %d, %I:%M %p %Z")


def send_email(subject: str, html_body: str) -> bool:
    """Send. Returns True on success; logs and returns False otherwise."""
    if not getattr(config, "EMAILS_ENABLED", True):
        log.info("emails disabled by user — skipped: %s", subject)
        return True  # treat as delivered so nothing retries or queues
    if not config.GMAIL_ADDRESS or not config.GMAIL_APP_PASSWORD:
        log.error("PC_GMAIL_ADDRESS / PC_GMAIL_APP_PASSWORD not set — "
                  "printing email to stdout instead")
        print("=" * 70)
        print("SUBJECT:", subject)
        print(html_to_text_preview(html_body))
        return False
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = config.GMAIL_ADDRESS
    msg["To"] = config.RECIPIENT
    msg.attach(MIMEText(html_to_text_preview(html_body), "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))
    try:
        ctx = ssl.create_default_context()
        with smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT,
                              context=ctx, timeout=30) as srv:
            srv.login(config.GMAIL_ADDRESS, config.GMAIL_APP_PASSWORD)
            srv.sendmail(config.GMAIL_ADDRESS, [config.RECIPIENT],
                         msg.as_string())
        log.info("email sent: %s", subject)
        return True
    except (smtplib.SMTPException, OSError) as e:
        log.error("email send failed: %s", e)
        return False


def html_to_text_preview(html: str) -> str:
    import re
    text = re.sub(r"<br\s*/?>", "\n", html)
    text = re.sub(r"</(tr|p|h\d|table)>", "\n", text)
    text = re.sub(r"</t[dh]>", "  ", text)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


# --------------------------------------------------------------- composition

_TD = 'style="padding:6px 8px;border-bottom:1px solid #ddd;font-size:14px"'
_TH = ('style="padding:6px 8px;text-align:left;background:#1a3c6e;'
       'color:#fff;font-size:13px"')


def _parse_iso(ts: "str | None"):
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def compose_platform_blocks(platform_blocks: list) -> str:
    """The answer sheet: every open platform question with our number."""
    if not platform_blocks:
        return ""
    sections = []
    n_changed = n_new = 0
    for blk in platform_blocks:
        dl = _parse_iso(blk.get("deadline"))
        rows = []
        for a in blk["answers"]:
            crowd = (f"{a['crowd']:.0%}" if a.get("crowd") is not None
                     else "—")
            flag = ""  # all categories fully modeled; no uncertainty flags
            prev = a.get("prev_p")
            row_style = ""
            badge = ""
            num_html = f"<b>{round(a['p'] * 100)}</b>"
            if prev is None:
                n_new += 1
                badge = (" <span style='background:#1a3c6e;color:#fff;"
                         "font-size:10px;padding:1px 5px;border-radius:3px'>"
                         "NEW</span>")
            elif abs(a["p"] - prev) >= 0.02:
                n_changed += 1
                row_style = "background:#fff3cd;"
                arrow = "▲" if a["p"] > prev else "▼"
                num_html = (f"<b style='font-size:17px'>"
                            f"{round(a['p'] * 100)}</b><br>"
                            f"<span style='font-size:11px;color:#b36b00'>"
                            f"{arrow} was {round(prev * 100)} — UPDATE THIS"
                            f"</span>")
            rows.append(
                f"<tr style='{row_style}'><td {_TD}>{a['question']}"
                f"{badge}{flag}</td>"
                f"<td {_TD} align='center' style='padding:6px 8px;"
                f"border-bottom:1px solid #ddd;font-size:16px'>"
                f"{num_html}</td>"
                f"<td {_TD} align='center' style='color:#888'>{crowd}</td>"
                f"</tr>")
        sections.append(f"""
<h3 style="font-size:16px;margin:18px 0 4px">{blk['home']} vs {blk['away']}
<span style="font-weight:normal;font-size:13px;color:#555"> — enter by
{fmt_local(dl) if dl else 'kickoff'}</span></h3>
<table cellspacing="0" width="100%">
<tr><th {_TH}>Question</th><th {_TH}>Enter</th><th {_TH}>Crowd</th></tr>
{''.join(rows)}
</table>""")
    summary = ""
    if n_changed:
        summary = (f"<p style='background:#fff3cd;border:1px solid #ffc107;"
                   f"padding:8px;font-size:14px'><b>{n_changed} number"
                   f"{'s' if n_changed != 1 else ''} changed since the last "
                   f"email</b> — highlighted in yellow below. If you already "
                   f"entered the old value, update it.</p>")
    elif n_new == 0:
        summary = ("<p style='font-size:13px;color:#2e7d32'>No changes since "
                   "the last email — nothing to re-enter.</p>")
    return (
        '<h2 style="color:#1a3c6e;margin-top:24px">📝 Your answer sheet '
        '(all open questions)</h2>' + summary +
        '<p style="font-size:13px;color:#555">The bot has already submitted '
        'these numbers automatically. To mirror them on your personal entry, '
        'set each slider to the <b>Enter</b> number. "Crowd" is the live '
        'field average — your score is relative to it.</p>'
        + "".join(sections))


def compose_daily(matches_with_preds: list, banners: list,
                  group_advance: "dict | None" = None,
                  platform_blocks: "list | None" = None) -> str:
    rows = []
    for m, pred in matches_with_preds:
        p = pred["p"]
        warn = ("<br><span style='color:#b30000;font-size:12px'>⚠ " +
                "; ".join(pred["warnings"]) + "</span>") if pred["warnings"] else ""
        stage_tag = {"group": "", "knockout": " 🏆x2", "final": " 🏆x3"}.get(
            m["stage"], "")
        adv = ""
        if m["stage"] in ("knockout", "final"):
            adv = (f"<br><b>To advance:</b> {m['home']} "
                   f"{pred['p_home_advance']:.0%} / {m['away']} "
                   f"{pred['p_away_advance']:.0%}"
                   "<br><span style='font-size:12px;color:#555'>"
                   "If the question is 90-min result use the W/D/L row; "
                   "if it is 'advances' use this line.</span>")
        rows.append(
            f"<tr><td {_TD}><b>{m['home']} vs {m['away']}</b>{stage_tag}"
            f"<br><span style='font-size:12px;color:#555'>deadline "
            f"{fmt_local(m['utc_datetime'])} — {m['venue']}</span>{warn}</td>"
            f"<td {_TD} align='center'><b>{p['home']:.0%}</b></td>"
            f"<td {_TD} align='center'><b>{p['draw']:.0%}</b></td>"
            f"<td {_TD} align='center'><b>{p['away']:.0%}</b>{adv}</td></tr>")

    banner_html = ""
    if banners:
        banner_html = ("<div style='background:#fff3cd;border:1px solid "
                       "#ffc107;padding:10px;margin:10px 0;font-size:14px'>"
                       + "<br>".join(f"⚠ {b}" for b in banners) + "</div>")

    adv_html = ""
    if group_advance:
        items = sorted(((t, p) for t, p in group_advance.items()
                        if not t.startswith("_")), key=lambda x: -x[1])
        cells = "".join(f"<td style='padding:2px 8px;font-size:12px'>"
                        f"{t} {p:.0%}</td>" + ("</tr><tr>" if i % 4 == 3 else "")
                        for i, (t, p) in enumerate(items))
        adv_html = ("<h3 style='font-size:15px'>P(advance to R32) — group sim"
                    "</h3><table><tr>" + cells + "</tr></table>")

    platform_html = compose_platform_blocks(platform_blocks or [])

    return f"""
<div style="font-family:Helvetica,Arial,sans-serif;max-width:640px;margin:auto">
<h2 style="color:#1a3c6e">⚽ Probability Cup — Daily Predictions</h2>
<p style="margin:10px 0">
<a href="{config.PLATFORM_URL}" style="background:#1a3c6e;color:#fff;
padding:10px 18px;text-decoration:none;border-radius:6px;font-size:15px;
display:inline-block">➜ Open SportsPredict &amp; enter predictions</a></p>
<p style="font-size:13px;color:#555">Generated
{datetime.now(timezone.utc).astimezone(local_tz()).strftime('%a %b %d %Y, %I:%M %p %Z')}.
All deadlines shown in your local time.</p>
{banner_html}
{platform_html}
<h2 style="color:#1a3c6e;margin-top:26px">Match model (reference)</h2>
<p style="font-size:13px;color:#555">W%=home win, D%=draw, L%=away win
(90 minutes) — the model behind the answer sheet above.</p>
<table cellspacing="0" width="100%">
<tr><th {_TH}>Match</th><th {_TH}>W%</th><th {_TH}>D%</th><th {_TH}>L%</th></tr>
{''.join(rows) if rows else f'<tr><td {_TD}>No matches in the next window.</td></tr>'}
</table>
{adv_html}
<p style="font-size:11px;color:#999">Probabilities clipped, whole percents,
W/D/L rows sum to 100. Update on the platform any time before kickoff —
re-run this script for fresher odds.
<a href="{config.PLATFORM_URL}">play.sportspredict.com</a></p>
</div>"""


def compose_weekly(report: dict, weight_info: dict,
                   calib_note: "str | None",
                   props_perf: "dict | None" = None) -> str:
    if report.get("n", 0) == 0:
        body = "<p>No settled predictions yet.</p>"
    else:
        def row(label, key):
            v = report.get(key)
            return (f"<tr><td {_TD}>{label}</td><td {_TD} align='center'>"
                    f"{v if v is not None else '—'}</td></tr>")
        calib_rows = "".join(
            f"<tr><td {_TD}>{c['predicted']:.0%} bucket (n={c['n']})</td>"
            f"<td {_TD} align='center'>{c['actual']:.0%}</td></tr>"
            for c in (report.get("calibration") or {}).values())
        body = f"""
<p>Settled matches: <b>{report['n']}</b> (each scores 3 binary questions)</p>
<table cellspacing="0" width="100%">
<tr><th {_TH}>Source</th><th {_TH}>Mean binary Brier (lower=better)</th></tr>
{row('Blended model (submitted)', 'model')}
{row('Market only (vig-free)', 'market')}
{row('Elo only', 'elo')}
{row('Baseline: always 50%', 'const_50')}
{row('Baseline: base rates 40/25/35', 'base_rates')}
</table>
<h3 style="font-size:15px">Calibration (predicted vs actual)</h3>
<table cellspacing="0" width="100%">
<tr><th {_TH}>Predicted</th><th {_TH}>Actual freq</th></tr>
{calib_rows or f'<tr><td {_TD}>Not enough data per bucket yet.</td></tr>'}
</table>"""

    props_html = ""
    if props_perf and props_perf.get("n"):
        cats = "".join(
            f"<tr><td {_TD}>{k}</td><td {_TD} align='center'>{v}</td></tr>"
            for k, v in (props_perf.get("by_category") or {}).items())
        props_html = f"""
<h3 style="font-size:15px">Platform questions ({props_perf['n']} settled)</h3>
<p style="font-size:14px">Mean Brier — ours: <b>{props_perf.get('ours')}</b>
vs crowd: <b>{props_perf.get('crowd')}</b>.
Estimated points vs field: <b>{props_perf.get('est_points_vs_crowd')}</b>
(positive = beating the crowd).</p>
<table cellspacing="0" width="100%">
<tr><th {_TH}>Category</th><th {_TH}>Mean Brier</th></tr>{cats}</table>"""

    sugg = weight_info.get("suggestion") or weight_info.get("note") \
        or "Current weights remain optimal on realized data."
    calib_html = f"<p style='color:#b30000'><b>{calib_note}</b></p>" \
        if calib_note else ""
    return f"""
<div style="font-family:Helvetica,Arial,sans-serif;max-width:640px;margin:auto">
<h2 style="color:#1a3c6e">📊 Probability Cup — Weekly Performance</h2>
{body}
{props_html}
<h3 style="font-size:15px">Weight optimizer</h3>
<p style="font-size:14px">{sugg}</p>
{calib_html}
<p style="font-size:11px;color:#999">Weights are changed manually in
config.py — see STRATEGY.md before applying suggestions.</p>
</div>"""
