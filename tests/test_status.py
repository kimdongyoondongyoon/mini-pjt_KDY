import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src import status  # noqa: E402

SNAP = status.load_snapshot()


def test_matches_expected_block():
    got = status.compute_all(SNAP)
    exp = SNAP["expected"]
    for k in ("programs", "files", "updates_excluding_unused", "near_expiry", "unused_paid"):
        g = {f: got[k][f] for f in exp[k]} if k in ("programs", "files") else got[k]  # newer extra fields
        assert g == exp[k], k


def test_as_of_fixed():
    assert status.as_of_date(SNAP) == date(2026, 11, 25)


def test_no_llm_imports():
    src = Path(status.__file__).read_text(encoding="utf-8")
    for bad in ("langchain", "boto3", "bedrock", "langgraph"):
        assert bad not in src


def _prog(**kw):
    base = {"name": "X", "kind": "win32", "install_date": "2024-01-01", "usage_evidence": [], "license": {}}
    base.update(kw)
    return base


def test_window_under_90_days_is_on_hold_with_dday():
    s = status.program_status(_prog(install_date="2026-10-26"), SNAP)
    assert s["status"] == "on_hold" and s["d_day"] == 60 and s["decidable_from"] == "2027-01-24"


def test_window_exactly_90_days_is_unused():
    s = status.program_status(_prog(install_date="2026-08-27"), SNAP)
    assert s["status"] == "unused"


def test_recent_use_is_in_use():
    ev = [{"source": "prefetch", "last_run": "2026-09-01T00:00:00+09:00"}]
    assert status.program_status(_prog(usage_evidence=ev), SNAP)["status"] == "in_use"


def test_store_app_untrackable():
    s = status.program_status(_prog(kind="store_app"), SNAP)
    assert s["status"] == "on_hold" and s["reason"] == "untrackable"


def test_file_without_evidence_on_hold_never_unused():
    s = status.file_status({"path": "a", "usage_evidence": []}, SNAP)
    assert s["status"] == "on_hold" and s["reason"] == "no_record_source"


def test_expiry_window_boundaries():
    def snap(exp):
        return {"as_of": SNAP["as_of"], "user_licenses": [{"name": "A", "expiry": exp}]}
    assert "A" in status.near_expiry(snap("2026-12-25"))      # D-30
    assert not status.near_expiry(snap("2026-12-26"))         # D-31
    assert not status.near_expiry({"as_of": SNAP["as_of"], "user_licenses": [{"name": "A", "expiry": None}]})


def test_reclaimable_bytes():
    assert status.compute_all(SNAP)["files"]["reclaimable_bytes"] == 26542080


def test_reclaimable_space_counts_only_unused_programs_with_a_known_size():
    import copy
    snap = copy.deepcopy(status.load_snapshot(status.SNAPSHOT_PATH))
    unused = status.compute_all(snap)["programs"]["unused"]
    by = {p["name"]: p for p in snap["programs"]}
    by[unused[0]]["size_bytes"] = 300 * 1024 * 1024
    in_use = next(p for p in snap["programs"] if status.program_status(p, snap)["status"] == "in_use")
    in_use["size_bytes"] = 999 * 1024 * 1024  # used programs never count
    r = status.compute_all(snap)["programs"]
    assert r["reclaimable_bytes"] == 300 * 1024 * 1024
    assert r["size_unknown"] == unused[1:]  # no size: listed, never guessed
