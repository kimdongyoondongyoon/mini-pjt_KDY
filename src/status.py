"""Deterministic status logic (no LLM). All dates are computed from the snapshot as_of."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

UNUSED_DAYS = 90
EXPIRY_WINDOW_DAYS = 30
OFFICE_EXT = (".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".hwp", ".hwpx", ".pdf")
SNAPSHOT_PATH = Path(__file__).resolve().parent.parent / "data" / "snapshot" / "snapshot.json"


LIVE_SNAPSHOT_PATH = SNAPSHOT_PATH.parent.parent / "live" / "snapshot.json"


def snapshot_source() -> str:
    """'live' only when SNAPSHOT_SOURCE=live (data/live/snapshot.json from src.collect); otherwise the eval snapshot."""
    import os
    return "live" if os.environ.get("SNAPSHOT_SOURCE", "").strip().lower() == "live" else "eval"


def load_snapshot(path: Path | str | None = None) -> dict:
    live = path is None and snapshot_source() == "live"
    path = path or (LIVE_SNAPSHOT_PATH if live else SNAPSHOT_PATH)
    with open(path, encoding="utf-8") as f:
        snap = json.load(f)
    if live:  # license facts the user entered after the last collection apply at once
        from .licenses import merge
        snap = merge(snap)
    return snap


def _d(value: str) -> date:
    return datetime.fromisoformat(value).date() if "T" in value else date.fromisoformat(value)


def as_of_date(snap: dict) -> date:
    return _d(snap["as_of"])


def _last_use(evidence: list[dict]) -> date | None:
    days = []
    for e in evidence:
        v = e.get("last_run") or e.get("last_opened") or e.get("last_used")
        if v:
            days.append(_d(v))
    return max(days) if days else None


def program_status(prog: dict, snap: dict) -> dict:
    today = as_of_date(snap)
    cov_raw = (snap["sources"].get("prefetch") or {}).get("coverage_since")
    last = _last_use(prog.get("usage_evidence", []))
    if last is not None and (today - last).days < UNUSED_DAYS:
        return {"status": "in_use", "last_use": last.isoformat(), "days_since_use": (today - last).days}
    if prog.get("kind") == "protected":  # security or device-management agent: never a cleanup candidate
        return {"status": "on_hold", "reason": "protected", "last_use": last.isoformat() if last else None,
                "detail": "protected (security or management software)"}
    # without the run history, or for things people never run directly, "no record" proves nothing
    if prog.get("kind") != "win32" or not cov_raw:
        why = ("Prefetch unavailable, run the collector as administrator" if not cov_raw and prog.get("kind") == "win32"
               else {"store_app": "store app", "component": "runtime/driver/component, not run directly"}.get(
                   prog.get("kind"), "exe location unknown"))
        return {"status": "on_hold", "reason": "untrackable", "detail": f"untrackable ({why})"}
    cov = _d(cov_raw)
    start = max(cov, _d(prog["install_date"]))
    observed = (today - start).days
    if observed >= UNUSED_DAYS:
        return {"status": "unused", "last_use": last.isoformat() if last else None,
                "days_since_use": (today - last).days if last else None, "observed_days": observed}
    decide = start + timedelta(days=UNUSED_DAYS)
    dday = (decide - today).days
    return {"status": "on_hold", "reason": "observing", "decidable_from": decide.isoformat(),
            "d_day": dday, "detail": f"observing; decidable from {decide.isoformat()} (D-{dday})"}


def file_status(f: dict, snap: dict) -> dict:
    today = as_of_date(snap)
    last = _last_use(f.get("usage_evidence", []))
    if last is None:
        detail = "no record source"
        # Office-style documents: last-access time is the only possible evidence, so say it is off.
        if (not snap["sources"]["last_access"]["enabled"]
                and _name(f["path"]).lower().endswith(OFFICE_EXT)):
            detail += " (last-access off)"
        return {"status": "on_hold", "reason": "no_record_source", "detail": detail}
    if (today - last).days < UNUSED_DAYS:
        return {"status": "in_use", "last_use": last.isoformat()}
    return {"status": "unused", "last_use": last.isoformat(), "days_since_use": (today - last).days}


def _name(path: str) -> str:
    return path.replace("\\", "/").rsplit("/", 1)[-1]


def near_expiry(snap: dict) -> dict:
    today = as_of_date(snap)
    out = {}
    for lic in snap.get("user_licenses", []):
        if not lic.get("expiry"):
            continue
        exp = _d(lic["expiry"])
        left = (exp - today).days
        if 0 <= left <= EXPIRY_WINDOW_DAYS:
            out[lic["name"]] = f"{exp.isoformat()} (D-{left})"
    return out


def compute_all(snap: dict) -> dict:
    progs = {p["name"]: program_status(p, snap) for p in snap["programs"]}
    files = {_name(f["path"]): file_status(f, snap) for f in snap["files"]}
    by_name = {p["name"]: p for p in snap["programs"]}

    def names(d, s):
        return [n for n, v in d.items() if v["status"] == s]

    p_unused = names(progs, "unused")
    f_unused = names(files, "unused")
    size = {_name(f["path"]): f["size_bytes"] for f in snap["files"]}
    updates = [u["name"] for u in snap.get("winget_updates", [])
               if u["installed"] != u["available"] and u["name"] not in p_unused]
    return {
        "programs": {
            "unused": p_unused,
            "on_hold": {n: v["detail"] for n, v in progs.items() if v["status"] == "on_hold"},
            "counts": {"unused": len(p_unused), "in_use": len(names(progs, "in_use")),
                       "on_hold": len(names(progs, "on_hold"))},
            # space freed by removing the unused programs (installer-reported, else the program folder measured);
            # programs without any size are listed, never guessed
            "reclaimable_bytes": sum(by_name[n].get("size_bytes") or 0 for n in p_unused),
            "size_unknown": [n for n in p_unused if not by_name[n].get("size_bytes")],
            "size_from_folder": [n for n in p_unused if by_name[n].get("size_source") == "folder"],
        },
        "files": {
            "unused": f_unused,
            "in_use": names(files, "in_use"),
            "on_hold": {n: v["detail"] for n, v in files.items() if v["status"] == "on_hold"},
            "counts": {"unused": len(f_unused), "in_use": len(names(files, "in_use")),
                       "on_hold": len(names(files, "on_hold"))},
            "reclaimable_bytes": sum(size[n] for n in f_unused),
        },
        "updates_excluding_unused": updates,
        "near_expiry": near_expiry(snap),
        "unused_paid": [n for n in p_unused if by_name[n]["license"].get("classification") == "commercial"],
    }
