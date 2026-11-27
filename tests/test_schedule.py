"""Automatic check schedule (src/schedule.py): validation of the three modes, status parsing, the
admin gate, and the values handed to PowerShell. PowerShell is faked: no task is ever registered."""
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from src import schedule

NOW = datetime(2026, 11, 27, 10, 0)


def test_daily_and_weekly_start_at_the_next_occurrence():
    later = schedule.validate({"mode": "daily", "time": "18:00"}, NOW)
    assert later["start_at"] == "2026-11-27 18:00" and later["interval"] == 1
    passed = schedule.validate({"mode": "daily", "time": "09:00"}, NOW)
    assert passed["start_at"] == "2026-11-28 09:00"  # never in the past, so nothing fires at once
    weekly = schedule.validate({"mode": "weekly", "days": ["Friday", "Monday"], "time": "07:30"}, NOW)
    assert weekly["days"] == ["Monday", "Friday"]


def test_every_n_days_from_a_start_date():
    p = schedule.validate({"mode": "interval", "interval": 15, "start": "2026-12-01", "time": "08:00"}, NOW)
    assert p["interval"] == 15 and p["start_at"] == "2026-12-01 08:00"
    same_day = schedule.validate({"mode": "interval", "interval": 30, "start": "2026-11-27", "time": "11:00"}, NOW)
    assert same_day["start_at"] == "2026-11-27 11:00"


@pytest.mark.parametrize("cfg", [
    {}, {"mode": "monthly", "time": "09:00"}, {"mode": "daily", "time": "24:00"},
    {"mode": "daily", "time": "09:00; Remove-Item C:\\"}, {"mode": "weekly", "days": [], "time": "09:00"},
    {"mode": "weekly", "days": ["Funday"], "time": "09:00"}, {"mode": "weekly", "days": "Monday", "time": "09:00"},
    {"mode": "interval", "interval": 1, "start": "2026-12-01", "time": "09:00"},
    {"mode": "interval", "interval": 91, "start": "2026-12-01", "time": "09:00"},
    {"mode": "interval", "interval": "7", "start": "2026-12-01", "time": "09:00"},
    {"mode": "interval", "interval": True, "start": "2026-12-01", "time": "09:00"},
    {"mode": "interval", "interval": 7, "start": "2026-11-27", "time": "09:00"},   # already passed today
    {"mode": "interval", "interval": 7, "start": "2026-02-30", "time": "09:00"},
    {"mode": "interval", "interval": 7, "start": "2028-01-01", "time": "09:00"},   # more than a year away
    {"mode": "interval", "interval": 7, "start": "12/01/2026", "time": "09:00"},
])
def test_anything_else_is_refused(cfg):
    with pytest.raises(schedule.ScheduleError):
        schedule.validate(cfg, NOW)


def test_parse_status_for_each_mode():
    assert schedule.parse_status('{"registered":false}') == {"registered": False}
    weekly = schedule.parse_status('{"registered":true,"kind":"MSFT_TaskWeeklyTrigger","days":42,"interval":0,'
                                   '"start":"2026-11-28T07:30:00","next":"2026-11-30T07:30:00"}')
    assert weekly["mode"] == "weekly" and weekly["days"] == ["Monday", "Wednesday", "Friday"] and weekly["time"] == "07:30"
    daily = schedule.parse_status('{"registered":true,"kind":"MSFT_TaskDailyTrigger","days":0,"interval":1,'
                                  '"start":"2026-11-28T09:00:00"}')
    assert daily["mode"] == "daily" and daily["interval"] == 1
    every = schedule.parse_status('{"registered":true,"kind":"MSFT_TaskDailyTrigger","days":0,"interval":15,'
                                  '"start":"2026-12-01T08:00:00"}')
    assert every["mode"] == "interval" and every["interval"] == 15 and every["start"] == "2026-12-01"


def test_utc_start_is_shown_in_local_time():
    utc = "2026-11-30T23:00:00Z"  # how New-ScheduledTaskTrigger stores 08:00 on 12-01 in Korea
    local = datetime(2026, 11, 30, 23, 0, tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
    r = schedule.parse_status('{"registered":true,"kind":"MSFT_TaskDailyTrigger","interval":15,"start":"%s"}' % utc)
    assert r["time"] == local.strftime("%H:%M") and r["start"] == local.date().isoformat()
    assert schedule._local("garbage") is None


def test_register_needs_admin_and_never_calls_powershell_without_it(monkeypatch):
    monkeypatch.setattr(schedule, "is_admin", lambda: False)
    monkeypatch.setattr(schedule, "_ps", lambda *a, **k: pytest.fail("must not run PowerShell"))
    with pytest.raises(schedule.ScheduleError, match="관리자"):
        schedule.register({"mode": "daily", "time": "09:00"})
    with pytest.raises(schedule.ScheduleError, match="관리자"):
        schedule.remove()


def test_register_passes_values_only_through_environment(monkeypatch):
    calls = []

    def fake_ps(script, extra_env=None):
        calls.append((script, extra_env or {}))
        out = ('{"registered":true,"kind":"MSFT_TaskDailyTrigger","days":0,"interval":15,'
               '"start":"2030-01-01T08:15:00"}')
        return subprocess.CompletedProcess([], 0, out if script is schedule._STATUS_PS else "", "")
    monkeypatch.setattr(schedule, "is_admin", lambda: True)
    monkeypatch.setattr(schedule, "_ps", fake_ps)
    start = datetime.now().date() + timedelta(days=30)
    r = schedule.register({"mode": "interval", "interval": 15, "start": start.isoformat(), "time": "08:15"})
    script, env = calls[0]
    assert script is schedule._REGISTER_PS and "08:15" not in script and start.isoformat() not in script
    assert env["STEWARD_MODE"] == "interval" and env["STEWARD_INTERVAL"] == "15"
    assert env["STEWARD_AT"] == f"{start.isoformat()} 08:15" and env["STEWARD_DIR"] == str(schedule.ROOT)
    assert r["registered"] and r["mode"] == "interval" and r["interval"] == 15 and r["admin"]


def test_failed_powershell_becomes_a_plain_message(monkeypatch):
    monkeypatch.setattr(schedule, "is_admin", lambda: True)
    monkeypatch.setattr(schedule, "_ps", lambda *a, **k: subprocess.CompletedProcess([], 1, "", "Access is denied"))
    with pytest.raises(schedule.ScheduleError, match="등록하지 못했어요"):
        schedule.register({"mode": "daily", "time": "23:59"})
