"""Windows Task Scheduler entry for the automatic check, managed from the web screen.

The user picks how often (every day, chosen weekdays, or every N days from a start date) and the
time; this module registers, reads or removes ONE task (TASK_NAME) that runs
`python -B -m src.daily_check` in the project folder. Nothing else in Task Scheduler is touched.
Values reach PowerShell only through environment variables and are validated first (fixed mode
and day names, whole numbers, YYYY-MM-DD, HH:MM), so nothing typed on the screen becomes a command.
Registering needs administrator rights (the task runs with the highest privileges so the check
can read Prefetch); reading the status does not."""
from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

TASK_NAME = "FileSteward Daily Check"
ROOT = Path(__file__).resolve().parent.parent
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MODES = ("daily", "weekly", "interval")
INTERVAL_MIN, INTERVAL_MAX = 2, 90
_BIT = {"Sunday": 1, "Monday": 2, "Tuesday": 4, "Wednesday": 8, "Thursday": 16, "Friday": 32, "Saturday": 64}
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_STATUS_PS = r"""
$t = Get-ScheduledTask -TaskName $env:STEWARD_TASK -ErrorAction SilentlyContinue
if (-not $t) { '{"registered":false}'; exit 0 }
$tr = $t.Triggers | Select-Object -First 1
$i = Get-ScheduledTaskInfo -TaskName $env:STEWARD_TASK
$next = if ($i.NextRunTime) { $i.NextRunTime.ToString('s') } else { $null }
$last = if ($i.LastRunTime -and $i.LastRunTime.Year -gt 2000) { $i.LastRunTime.ToString('s') } else { $null }
[pscustomobject]@{ registered = $true; kind = $tr.CimClass.CimClassName; days = [int]$tr.DaysOfWeek;
  interval = [int]$tr.DaysInterval; start = $tr.StartBoundary; next = $next; last = $last;
  last_result = [int64]$i.LastTaskResult; state = "$($t.State)" } | ConvertTo-Json -Compress
"""

_REGISTER_PS = r"""
$ErrorActionPreference = 'Stop'
$at = [datetime]::ParseExact($env:STEWARD_AT, 'yyyy-MM-dd HH:mm', [Globalization.CultureInfo]::InvariantCulture)
if ($env:STEWARD_MODE -eq 'weekly') {
  $tr = New-ScheduledTaskTrigger -Weekly -DaysOfWeek ($env:STEWARD_DAYS -split ',') -At $at
} else {
  $tr = New-ScheduledTaskTrigger -Daily -DaysInterval ([int]$env:STEWARD_INTERVAL) -At $at
}
$a = New-ScheduledTaskAction -Execute $env:STEWARD_PY -Argument '-B -m src.daily_check' -WorkingDirectory $env:STEWARD_DIR
$p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest
$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 30)
Register-ScheduledTask -TaskName $env:STEWARD_TASK -Action $a -Trigger $tr -Principal $p -Settings $s `
  -Description 'File Steward read-only check (never deletes anything)' -Force | Out-Null
"""

_REMOVE_PS = r"""
$ErrorActionPreference = 'Stop'
if (Get-ScheduledTask -TaskName $env:STEWARD_TASK -ErrorAction SilentlyContinue) {
  Unregister-ScheduledTask -TaskName $env:STEWARD_TASK -Confirm:$false
}
"""


class ScheduleError(Exception):
    """A message that can be shown to the user as is."""


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def _ps(script: str, extra_env: dict | None = None) -> subprocess.CompletedProcess:
    env = {**os.environ, "STEWARD_TASK": TASK_NAME, **(extra_env or {})}
    return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                          env=env, shell=False, timeout=60, capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def validate(cfg: dict, now: datetime | None = None) -> dict:
    """The screen's choice as a checked plan with its first run. Raises ScheduleError otherwise.

    daily    every day at `time`
    weekly   on `days` at `time`
    interval every `interval` days (2 to 90) from `start` (a date, today or later) at `time`"""
    now = now or datetime.now()
    if not isinstance(cfg, dict) or cfg.get("mode") not in MODES:
        raise ScheduleError("점검 주기를 골라 주세요.")
    t = cfg.get("time")
    if not isinstance(t, str) or not _TIME.match(t):
        raise ScheduleError("시간을 00:00~23:59 형식으로 골라 주세요.")
    hh, mm = map(int, t.split(":"))
    mode = cfg["mode"]
    plan = {"mode": mode, "time": t, "days": list(DAYS), "interval": 1}
    if mode == "weekly":
        days = cfg.get("days")
        if not isinstance(days, list) or not days or any(d not in DAYS for d in days):
            raise ScheduleError("요일을 하나 이상 골라 주세요.")
        plan["days"] = [d for d in DAYS if d in days]
    if mode == "interval":
        n = cfg.get("interval")
        if not isinstance(n, int) or isinstance(n, bool) or not INTERVAL_MIN <= n <= INTERVAL_MAX:
            raise ScheduleError(f"며칠마다 점검할지 {INTERVAL_MIN}~{INTERVAL_MAX}일 사이로 골라 주세요.")
        s = cfg.get("start")
        try:
            if not isinstance(s, str) or not _DATE.match(s):
                raise ValueError
            start_day = date.fromisoformat(s)
        except ValueError:
            raise ScheduleError("첫 점검 날짜를 골라 주세요.") from None
        first = datetime.combine(start_day, datetime.min.time()).replace(hour=hh, minute=mm)
        if first <= now:
            raise ScheduleError("첫 점검 시각이 이미 지났어요. 날짜나 시간을 뒤로 골라 주세요.")
        if start_day > now.date() + timedelta(days=365):
            raise ScheduleError("첫 점검 날짜는 1년 안으로 골라 주세요.")
        plan["interval"] = n
    else:
        first = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if first <= now:  # never start in the past, so registering never fires a "missed" run at once
            first += timedelta(days=1)
    plan["start_at"] = first.strftime("%Y-%m-%d %H:%M")
    return plan


def _local(start: str | None) -> datetime | None:
    """Task Scheduler keeps the start as UTC ('...T22:30:00Z' for 07:30 in Korea) or as local time."""
    try:
        t = datetime.fromisoformat(start or "")
    except ValueError:
        return None
    return t.astimezone().replace(tzinfo=None) if t.tzinfo else t


def parse_status(raw: str) -> dict:
    """PowerShell's JSON as the same plan shape the screen sends."""
    s = json.loads(raw.strip().splitlines()[-1])
    if not s.get("registered"):
        return {"registered": False}
    start = _local(s.get("start"))
    if "Weekly" in (s.get("kind") or ""):
        mode, days, interval = "weekly", [d for d in DAYS if s.get("days", 0) & _BIT[d]], 1
    else:
        interval = max(1, int(s.get("interval") or 1))
        mode, days = ("interval" if interval > 1 else "daily"), list(DAYS)
    return {"registered": True, "mode": mode, "days": days, "interval": interval,
            "start": start.date().isoformat() if start else None,
            "time": start.strftime("%H:%M") if start else None,
            "next": s.get("next"), "last": s.get("last"), "last_result": s.get("last_result"),
            "state": s.get("state")}


def status() -> dict:
    r = _ps(_STATUS_PS)
    if r.returncode != 0 or not r.stdout.strip():
        raise ScheduleError("작업 스케줄러 상태를 읽지 못했어요.")
    return {**parse_status(r.stdout), "admin": is_admin()}


def register(cfg: dict) -> dict:
    plan = validate(cfg)
    if not is_admin():
        raise ScheduleError("자동 점검 등록은 관리자 권한이 필요해요. 관리자 터미널에서 화면을 다시 열어 주세요.")
    r = _ps(_REGISTER_PS, {"STEWARD_MODE": plan["mode"], "STEWARD_DAYS": ",".join(plan["days"]),
                           "STEWARD_INTERVAL": str(plan["interval"]), "STEWARD_AT": plan["start_at"],
                           "STEWARD_PY": sys.executable, "STEWARD_DIR": str(ROOT)})
    if r.returncode != 0:
        raise ScheduleError("등록하지 못했어요. 관리자 권한과 작업 스케줄러 서비스를 확인해 주세요.")
    return status()


def remove() -> dict:
    if not is_admin():
        raise ScheduleError("자동 점검 해제는 관리자 권한이 필요해요. 관리자 터미널에서 화면을 다시 열어 주세요.")
    r = _ps(_REMOVE_PS)
    if r.returncode != 0:
        raise ScheduleError("해제하지 못했어요. 관리자 권한을 확인해 주세요.")
    return status()
