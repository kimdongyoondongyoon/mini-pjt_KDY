"""Daily read-only check (run by Windows Task Scheduler, not by the chat agent).
Collects the live snapshot, finds programs that newly became 'unused' since the last check and
licenses expiring within 30 days, writes a report, and shows one Windows notification.
It never deletes, uninstalls or changes anything.

Run:       python -B -m src.daily_check [--no-notify], or the check button on the web screen
Register:  see REGISTER_HINT (registering the task is a system change; the user does it)"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime

from . import collect, status

STATE = collect.LIVE_DIR / "daily_state.json"
REPORT = collect.LIVE_DIR / "daily_report.txt"
REGISTER_HINT = ("Register-ScheduledTask in an administrator PowerShell with -WorkingDirectory set to the "
                 "project folder, LogonType Interactive, RunLevel Highest (Prefetch needs administrator rights); "
                 "see README section 4")

# Windows PowerShell 5.1 toast. Text comes from environment variables, never from the command line.
_TOAST_PS = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$n = $t.GetElementsByTagName('text')
$n.Item(0).AppendChild($t.CreateTextNode($env:STEWARD_TITLE)) | Out-Null
$n.Item(1).AppendChild($t.CreateTextNode($env:STEWARD_BODY)) | Out-Null
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($t))
"""


def check(snap: dict, previous_unused: list[str]) -> dict:
    r = status.compute_all(snap)
    unused = r["programs"]["unused"]
    return {"as_of": snap["as_of"], "unused": unused,
            "new_unused": [n for n in unused if n not in set(previous_unused)],
            "near_expiry": r["near_expiry"], "counts": r["programs"]["counts"],
            "file_counts": r["files"]["counts"]}


def message(res: dict) -> tuple[str, str] | None:
    """Notification text, or None when there is nothing new to tell."""
    parts = []
    if res["new_unused"]:
        parts.append(f"새로 미사용이 된 프로그램 {len(res['new_unused'])}개: " + ", ".join(res["new_unused"][:3]))
    if res["near_expiry"]:
        parts.append("만료 임박: " + ", ".join(f"{k} {v}" for k, v in list(res["near_expiry"].items())[:2]))
    if not parts:
        return None
    return "SW 자산 관리 점검", " / ".join(parts) + ". 정리는 대화에서 승인한 뒤에만 해요."


def notify(title: str, body: str) -> bool:
    env = {**os.environ, "STEWARD_TITLE": title, "STEWARD_BODY": body}
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _TOAST_PS],
                           env=env, shell=False, timeout=60, capture_output=True)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


def run(notify_user: bool = True) -> dict:
    """One read-only check: collect, compare with the last check, append to the report, maybe notify.
    Shared by the command line, the Task Scheduler and the web screen's check button."""
    snap = collect.build()
    collect.LIVE_DIR.mkdir(parents=True, exist_ok=True)
    collect.LIVE_SNAPSHOT.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    prev = json.loads(STATE.read_text(encoding="utf-8")).get("unused", []) if STATE.exists() else []
    res = check(snap, prev)
    STATE.write_text(json.dumps({"as_of": res["as_of"], "unused": res["unused"]}, ensure_ascii=False), encoding="utf-8")
    msg = message(res)
    res["notified"] = bool(msg and notify_user and notify(*msg))
    res["prefetch_available"] = bool((snap["sources"].get("prefetch") or {}).get("available"))
    lines = [f"[{datetime.now():%Y-%m-%d %H:%M}] 프로그램 {res['counts']} 파일 {res['file_counts']}",
             f"  미사용: {', '.join(res['unused']) or '없음'}",
             f"  새로 미사용: {', '.join(res['new_unused']) or '없음'}",
             f"  만료 임박: {res['near_expiry'] or '없음'}",
             f"  알림: {'보냄' if res['notified'] else '없음'}"]
    with REPORT.open("a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    res["lines"] = lines
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="src.daily_check")
    ap.add_argument("--no-notify", action="store_true", help="write the report only")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print("\n".join(run(notify_user=not args.no_notify)["lines"]))
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
