"""License register for 내 PC: which installed programs are paid, their edition, price, period and expiry.

Where the facts come from, in order:
  1. what the user entered on the screen (or imported from a purchase list CSV): data/live/user_licenses.json
  2. the company price table (data/policy/price_table.md) for the price and edition
  3. the collector's classification (a program in the price table with a price is paid)
License keys and license files are never read: keys are security data and every vendor keeps them elsewhere.

Only 내 PC data is editable; the evaluation snapshot is fixed so the evaluation always gives the same answers.
Every value from the screen is checked here before it is stored."""
from __future__ import annotations

import csv
import io
import json
import os
import re
import tempfile
import threading
from datetime import date, datetime
from pathlib import Path

from . import status

USER_LICENSES = status.LIVE_SNAPSHOT_PATH.parent / "user_licenses.json"
PERIODS = ("연", "월", "영구")
MAX_PRICE = 100_000_000
MAX_TEXT = 80
_PERIOD_WORDS = {"1년": "연", "년": "연", "연간": "연", "매년": "연", "1개월": "월", "개월": "월", "월간": "월",
                 "매월": "월", "평생": "영구", "무기한": "영구"}
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_FIELDS = ("edition", "price_krw", "period", "expiry", "note")
_LOCK = threading.RLock()  # the web server is threaded; one license write (and read) at a time


class LicenseError(Exception):
    """A message that can be shown to the user as is."""


def load_user() -> list[dict]:
    with _LOCK:  # never read while another thread swaps the file in (Windows refuses the swap)
        try:
            data = json.loads(USER_LICENSES.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return []
    return [e for e in data if isinstance(e, dict) and e.get("name")] if isinstance(data, list) else []


def _save(entries: list[dict]) -> None:
    """Write then swap, so a crash never leaves half a file. Callers hold _LOCK for the whole
    read-change-write; the temp file has its own name so two writers never share it."""
    USER_LICENSES.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".user_licenses.", suffix=".tmp", dir=USER_LICENSES.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(entries, ensure_ascii=False, indent=1))
        os.replace(tmp, USER_LICENSES)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _text(v) -> str:
    return _CTRL.sub("", str(v or "")).strip()[:MAX_TEXT]


def validate(raw: dict, installed: list[str]) -> dict:
    """One entry from the screen or a CSV row, checked. Raises LicenseError with the reason."""
    if not isinstance(raw, dict):
        raise LicenseError("입력 형식이 잘못됐어요.")
    name = _text(raw.get("name"))
    if name not in installed:
        raise LicenseError(f"설치된 프로그램 이름이 아니에요: {name or '(빈 이름)'}")
    out = {"name": name, "entered_by": "user", "updated": datetime.now().strftime("%Y-%m-%d")}
    paid = raw.get("paid")
    if paid not in (None, True, False):
        raise LicenseError("유료 여부가 잘못됐어요.")
    out["paid"] = paid
    out["edition"] = _text(raw.get("edition")) or None
    out["note"] = _text(raw.get("note")) or None
    price = raw.get("price_krw")
    if price in (None, ""):
        out["price_krw"] = None
    else:
        try:  # spreadsheet styles: "99,700,000", "₩99,700,000", "27500원"
            price = int(re.sub(r"[,\s₩원]", "", str(price)))
        except ValueError:
            raise LicenseError("금액은 숫자로 넣어 주세요.") from None
        if not 0 <= price <= MAX_PRICE:
            raise LicenseError("금액은 0원부터 1억 원 사이로 넣어 주세요.")
        out["price_krw"] = price
    period = _PERIOD_WORDS.get(str(raw.get("period") or "").strip().replace(" ", ""), raw.get("period")) or None
    if period is not None and period not in PERIODS:
        raise LicenseError("기간은 연, 월, 영구 중에서 골라 주세요.")
    out["period"] = period
    expiry = str(raw.get("expiry") or "").strip() or None
    if expiry is not None:
        try:  # Excel writes dates as 20261130, 2026-11-30, 2026/11/30 or 2026.11.30
            m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})|(\d{4})[-./](\d{1,2})[-./](\d{1,2})\.?", expiry)
            if not m:
                raise ValueError
            y, mo, dd = (m.group(1), m.group(2), m.group(3)) if m.group(1) else (m.group(4), m.group(5), m.group(6))
            d = date(int(y), int(mo), int(dd))
        except ValueError:
            raise LicenseError("만료일은 2027-03-31처럼 연-월-일로 넣어 주세요.") from None
        if not 2000 <= d.year <= 2100:
            raise LicenseError("만료일이 너무 멀거나 오래됐어요.")
        expiry = d.isoformat()
    out["expiry"] = expiry
    return out


def _require_live() -> None:
    if status.snapshot_source() != "live":
        raise LicenseError("평가용 예시 데이터는 바꿀 수 없어요. 맨 위에서 '내 PC'로 바꾼 뒤 입력해 주세요.")


def upsert(raw: dict) -> dict:
    _require_live()
    entry = validate(raw, [p["name"] for p in status.load_snapshot()["programs"]])
    with _LOCK:  # read-change-write as one step: concurrent saves must not drop each other
        _save([e for e in load_user() if e["name"] != entry["name"]] + [entry])
    return entry


def remove(name: str) -> None:
    _require_live()
    with _LOCK:
        _save([e for e in load_user() if e["name"] != _text(name)])


def import_csv(text: str) -> dict:
    """A purchase list: header row with name, edition, price_krw, period, expiry, note (Korean headers too).
    Every row is checked on its own; good rows are saved, bad rows come back with their reason."""
    _require_live()
    if not isinstance(text, str) or not text.strip():
        raise LicenseError("CSV 내용이 비어 있어요.")
    alias = {"프로그램": "name", "이름": "name", "에디션": "edition", "금액": "price_krw", "기간": "period",
             "만료일": "expiry", "메모": "note", "유료": "paid"}
    text = text.lstrip("﻿")
    header = text.splitlines()[0] if text.splitlines() else ""
    sep = max((",", "\t", ";"), key=header.count)  # Excel "텍스트(탭으로 분리)" and some locales use tab or ;
    rows = list(csv.DictReader(io.StringIO(text), delimiter=sep))
    if not rows:
        raise LicenseError("CSV에 머리글 줄과 내용이 있어야 해요.")
    installed = [p["name"] for p in status.load_snapshot()["programs"]]
    with _LOCK:
        entries = {e["name"]: e for e in load_user()}
        saved, errors = [], []
        for i, row in enumerate(rows[:500], start=2):  # line 1 is the header
            r = {alias.get((k or "").strip(), (k or "").strip()): (v or "").strip() for k, v in row.items()}
            r["paid"] = True  # a purchase list holds paid licenses
            try:
                e = validate(r, installed)
            except LicenseError as ex:
                errors.append({"line": i, "error": str(ex)})
                continue
            # only cells that have a value replace what was entered before; a missing column or an empty
            # cell keeps the old value (a list with just names and prices must not wipe expiry dates)
            given = {k for k in _FIELDS if str(r.get(k) or "").strip()}
            old = entries.get(e["name"])
            entries[e["name"]] = {**old, **{k: e[k] for k in given}, "paid": True, "updated": e["updated"]} if old else e
            saved.append(e["name"])
        if saved:
            _save(list(entries.values()))
    return {"saved": saved, "errors": errors}


def merge(snap: dict) -> dict:
    """내 PC snapshot with the latest user entries applied, so every screen, tool and check reads the same
    facts right after an edit (no re-collection needed)."""
    entries = load_user()
    snap["user_licenses"] = entries
    by = {e["name"]: e for e in entries}
    for p in snap.get("programs", []):
        e = by.get(p["name"])
        if e and e.get("paid") is not None:
            p["license"] = {**(p.get("license") or {}), "classification": "commercial" if e["paid"] else "free",
                            "source": "user"}
    return snap


def register(snap: dict) -> dict:
    """Rows for the license tab: every paid program, with price, expiry and whether it is still used."""
    from .tools import _match, parse_price_table
    table = parse_price_table()
    user = {e["name"]: e for e in snap.get("user_licenses", [])}
    today = status.as_of_date(snap)
    rows = []
    for p in snap["programs"]:
        e = user.get(p["name"], {})
        t = next((r for r in table if _match(p["name"], r["program"]) or _match(r["program"], p["name"])), None)
        paid = e.get("paid")
        if paid is None:
            paid = (p.get("license") or {}).get("classification") == "commercial" or bool(t and t["price_krw"] > 0)
        if not paid:
            continue
        price, price_source = (e["price_krw"], "직접 입력") if e.get("price_krw") is not None else \
            ((t["price_krw"], "단가표") if t else (None, None))
        period = e.get("period") or (("연" if "년" in t["period"] or "연" in t["period"] else t["period"]) if t else None)
        left = (status._d(e["expiry"]) - today).days if e.get("expiry") else None
        st = status.program_status(p, snap)["status"]
        rows.append({"name": p["name"], "edition": e.get("edition") or (t["edition"] if t else None),
                     "price_krw": price, "price_source": price_source, "period": period,
                     "expiry": e.get("expiry"), "days_left": left,
                     "near_expiry": left is not None and 0 <= left <= status.EXPIRY_WINDOW_DAYS,
                     "expired": left is not None and left < 0,
                     "usage": st, "unused_paid": st == "unused", "note": e.get("note"),
                     "user_entered": bool(e)})
    rows.sort(key=lambda r: (not r["unused_paid"], not (r["near_expiry"] or r["expired"]), r["name"].lower()))
    yearly = lambda r: (r["price_krw"] or 0) * (12 if r["period"] == "월" else 1) if r["period"] != "영구" else 0
    return {"rows": rows, "as_of": snap["as_of"],
            "paid": len(rows), "yearly_total": sum(yearly(r) for r in rows),
            "unused_paid_yearly": sum(yearly(r) for r in rows if r["unused_paid"]),
            "near_expiry": sum(1 for r in rows if r["near_expiry"] or r["expired"]),
            "no_price": sum(1 for r in rows if r["price_krw"] is None),
            "installed": sorted(p["name"] for p in snap["programs"]),
            "editable": status.snapshot_source() == "live"}
