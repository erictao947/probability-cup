"""Death alert. Run by cron every ~20 min: if the bot has not submitted in
STALE_MIN minutes, email Eric ONCE per outage (a marker file prevents spam;
cleared automatically when the bot recovers). This exists because the bot once
died silently for ~5 days during the knockouts and nobody noticed. Gmail creds
come from the launchd plist (cron has Full Disk Access).
"""

import smtplib
import ssl
import subprocess
import time
from email.mime.text import MIMEText
from pathlib import Path

# Self-locating: the project folder has moved several times; find it so the
# watchdog never checks a stale path (which would false-alarm forever).
_CANDIDATES = [
    Path("/Users/erict/Documents/claude/probability_cup"),
    Path("/Users/erict/Documents/probability_cup"),
    Path("/Users/erict/probability_cup"),
    Path(__file__).resolve().parent,
]
D = next((c for c in _CANDIDATES if (c / "data" / "submitted.json").exists()),
         Path(__file__).resolve().parent)
PLIST = Path.home() / "Library/LaunchAgents/com.erictao.pcup.daily.plist"
STALE_MIN = 70
MARKER = D / "logs/.watchdog_alerted"


def _plist(key: str) -> str:
    try:
        return subprocess.check_output(
            ["/usr/bin/plutil", "-extract", f"EnvironmentVariables.{key}",
             "raw", "-o", "-", str(PLIST)], text=True).strip()
    except Exception:  # noqa: BLE001
        return ""


def main():
    sub = D / "data/submitted.json"
    age_min = (time.time() - sub.stat().st_mtime) / 60 if sub.exists() else 1e9
    if age_min <= STALE_MIN:
        if MARKER.exists():
            MARKER.unlink()                      # recovered -> reset alert
        print(f"{time.strftime('%Y-%m-%d %H:%M')} ok ({age_min:.0f} min)")
        return
    if MARKER.exists():
        print(f"{time.strftime('%Y-%m-%d %H:%M')} still down, already alerted")
        return
    addr, pw = _plist("PC_GMAIL_ADDRESS"), _plist("PC_GMAIL_APP_PASSWORD")
    if not addr or not pw:
        print("no gmail creds in plist; cannot alert")
        return
    body = (f"Probability Cup bot has not submitted in {int(age_min)} minutes.\n"
            f"Last submission file: {sub}\n"
            f"Check: tail ~/Documents/probability_cup/logs/cron.log\n"
            f"It may need a manual run or the folder may have moved.")
    msg = MIMEText(body)
    msg["Subject"] = "PCUP BOT DOWN (no submission in over an hour)"
    msg["From"], msg["To"] = addr, addr
    try:
        ctx = ssl.create_default_context()
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ctx) as s:
            s.login(addr, pw)
            s.send_message(msg)
        MARKER.write_text(str(time.time()))
        print(f"{time.strftime('%Y-%m-%d %H:%M')} ALERT SENT ({age_min:.0f} min)")
    except Exception as e:  # noqa: BLE001
        print(f"alert send failed: {e}")


if __name__ == "__main__":
    main()
