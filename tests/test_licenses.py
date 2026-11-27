"""License register (src/licenses.py): checks on every value, saving, the live data merge every screen and tool
reads, CSV import, the evaluation-data lock and the totals. Uses a copy of the eval snapshot as "내 PC" data."""
import json
import shutil

import pytest

from src import licenses, status, tools


@pytest.fixture
def mine(monkeypatch, tmp_path):
    live = tmp_path / "snapshot.json"
    shutil.copy(status.SNAPSHOT_PATH, live)
    monkeypatch.setattr(status, "LIVE_SNAPSHOT_PATH", live)
    monkeypatch.setattr(licenses, "USER_LICENSES", tmp_path / "user_licenses.json")
    monkeypatch.setenv("SNAPSHOT_SOURCE", "live")
    return tmp_path


INSTALLED = ["반디집 (Bandizip) Professional", "Figma", "WinRAR"]


@pytest.mark.parametrize("raw, msg", [
    ({"name": "없는 프로그램"}, "설치된 프로그램"),
    ({"name": "Figma", "price_krw": "십만"}, "숫자"),
    ({"name": "Figma", "price_krw": -1}, "1억"),
    ({"name": "Figma", "price_krw": 200_000_000}, "1억"),
    ({"name": "Figma", "period": "주"}, "기간"),
    ({"name": "Figma", "expiry": "내년 3월"}, "연-월-일"),
    ({"name": "Figma", "expiry": "2027-02-30"}, "연-월-일"),
    ({"name": "Figma", "expiry": "20271340"}, "연-월-일"),
    ({"name": "Figma", "expiry": "3000-01-01"}, "너무"),
    ({"name": "Figma", "paid": "yes"}, "유료"),
    ("Figma", "형식"),
])
def test_every_value_is_checked(raw, msg):
    with pytest.raises(licenses.LicenseError, match=msg):
        licenses.validate(raw, INSTALLED)


def test_text_is_cleaned_and_cut():
    e = licenses.validate({"name": "Figma", "edition": "Pro\x00\x1b[31m" + "x" * 200, "price_krw": "180,000"}, INSTALLED)
    assert "\x00" not in e["edition"] and "\x1b" not in e["edition"] and len(e["edition"]) <= licenses.MAX_TEXT
    assert e["price_krw"] == 180000


def test_entry_applies_everywhere_without_recollecting(mine):
    licenses.upsert({"name": "WinRAR", "paid": True, "edition": "기업용", "price_krw": "33000", "period": "연",
                     "expiry": "2026-12-01", "note": "구매팀"})
    snap = status.load_snapshot()
    winrar = next(p for p in snap["programs"] if p["name"] == "WinRAR")
    assert winrar["license"]["classification"] == "commercial" and winrar["license"]["source"] == "user"
    assert "WinRAR" in status.near_expiry(snap)  # D-6 from the snapshot date: the left panel and daily check see it
    r = tools.lookup_program_license("WinRAR", snap)
    assert r["price"][0]["price_krw"] == 33000 and r["user_license"]["d_day"] == "D-6"
    row = next(x for x in licenses.register(snap)["rows"] if x["name"] == "WinRAR")
    assert row["price_source"] == "직접 입력" and row["near_expiry"] and row["edition"] == "기업용"


def test_marking_free_removes_it_and_remove_restores(mine):
    licenses.upsert({"name": "Figma", "paid": False})
    reg = licenses.register(status.load_snapshot())
    assert "Figma" not in [r["name"] for r in reg["rows"]]
    licenses.remove("Figma")
    assert "Figma" in [r["name"] for r in licenses.register(status.load_snapshot())["rows"]]


def test_totals_count_months_twelve_times_and_skip_perpetual(mine):
    licenses.upsert({"name": "Figma", "paid": True, "price_krw": 10000, "period": "월"})
    licenses.upsert({"name": "WinRAR", "paid": True, "price_krw": 50000, "period": "영구"})
    reg = licenses.register(status.load_snapshot())
    rows = {r["name"]: r for r in reg["rows"]}
    yearly = sum((r["price_krw"] or 0) * (12 if r["period"] == "월" else 1) for r in reg["rows"] if r["period"] != "영구")
    assert reg["yearly_total"] == yearly and rows["Figma"]["price_krw"] == 10000
    unused = [r for r in reg["rows"] if r["unused_paid"]]
    assert unused and reg["rows"][0]["unused_paid"]  # what costs money without being used comes first


def test_csv_import_saves_good_rows_and_explains_bad_ones(mine):
    text = "﻿프로그램,에디션,금액,기간,만료일,메모\nWinRAR,기업용,33000,연,2027-03-31,구매팀\n없는것,x,1,연,,\nFigma,Pro,abc,연,,\n"
    r = licenses.import_csv(text)
    assert r["saved"] == ["WinRAR"] and [e["line"] for e in r["errors"]] == [3, 4]
    saved = json.loads(licenses.USER_LICENSES.read_text(encoding="utf-8"))
    assert saved[0]["name"] == "WinRAR" and saved[0]["paid"] is True and saved[0]["expiry"] == "2027-03-31"
    with pytest.raises(licenses.LicenseError):
        licenses.import_csv("   ")


def test_evaluation_data_is_never_changed(monkeypatch, tmp_path):
    monkeypatch.delenv("SNAPSHOT_SOURCE", raising=False)
    monkeypatch.setattr(licenses, "USER_LICENSES", tmp_path / "u.json")
    for call in (lambda: licenses.upsert({"name": "WinRAR", "paid": True}), lambda: licenses.remove("WinRAR"),
                 lambda: licenses.import_csv("프로그램\nWinRAR\n")):
        with pytest.raises(licenses.LicenseError, match="평가용"):
            call()
    assert not (tmp_path / "u.json").exists()
    assert licenses.register(status.load_snapshot())["editable"] is False


def test_broken_file_reads_as_empty(mine):
    licenses.USER_LICENSES.write_text("{not json", encoding="utf-8")
    assert licenses.load_user() == []
    licenses.USER_LICENSES.write_text(json.dumps([{"no": "name"}, {"name": "Figma"}]), encoding="utf-8")
    assert [e["name"] for e in licenses.load_user()] == ["Figma"]


def test_file_saved_by_notepad_with_bom_still_reads(mine):
    licenses.USER_LICENSES.write_bytes("\ufeff".encode() + json.dumps([{"name": "Figma"}]).encode())
    assert [e["name"] for e in licenses.load_user()] == ["Figma"]


def test_excel_style_dates_prices_and_periods_are_understood():
    for raw, want in [("20261130", "2026-11-30"), ("2026/11/30", "2026-11-30"), ("2026.11.30.", "2026-11-30"),
                      ("2026-1-5", "2026-01-05")]:
        assert licenses.validate({"name": "Figma", "expiry": raw}, INSTALLED)["expiry"] == want
    e = licenses.validate({"name": "Figma", "price_krw": "₩99,700,000", "period": "1년"}, INSTALLED)
    assert e["price_krw"] == 99_700_000 and e["period"] == "연"
    assert licenses.validate({"name": "Figma", "period": "1개월"}, INSTALLED)["period"] == "월"


def test_csv_saved_by_excel_as_tab_separated_text(mine):
    # what Excel writes for the sample (decoded from CP949 by the screen): tabs, CRLF, compact date
    text = "프로그램\t에디션\t금액\t기간\t만료일\t메모\r\nWinRAR\t기업용\t99700000\t연\t20261130\t\r\n"
    r = licenses.import_csv(text)
    assert r["saved"] == ["WinRAR"] and r["errors"] == []
    saved = licenses.load_user()[0]
    assert saved["expiry"] == "2026-11-30" and saved["price_krw"] == 99_700_000
    assert licenses.import_csv("프로그램;금액\nFigma;1000\n")["saved"] == ["Figma"]  # semicolon locales


def test_partial_csv_keeps_values_entered_before(mine):
    licenses.upsert({"name": "WinRAR", "paid": True, "expiry": "2027-01-31", "note": "구매팀", "edition": "기업용"})
    licenses.import_csv("프로그램,금액,만료일\nWinRAR,33000,\n")  # no edition/note columns, empty expiry cell
    e = licenses.load_user()[0]
    assert e["price_krw"] == 33000 and e["expiry"] == "2027-01-31" and e["note"] == "구매팀" and e["edition"] == "기업용"
    licenses.import_csv("프로그램,만료일\nWinRAR,2028-01-31\n")  # a value that is given does replace
    assert licenses.load_user()[0]["expiry"] == "2028-01-31" and licenses.load_user()[0]["price_krw"] == 33000


def test_concurrent_saves_keep_every_entry(mine):
    import threading
    names = ["WinRAR", "Figma", "7-Zip", "Adobe Acrobat Pro"]
    errors = []

    def save(n):
        try:
            licenses.upsert({"name": n, "paid": True})
        except Exception as ex:  # noqa: BLE001
            errors.append(repr(ex))
    threads = [threading.Thread(target=save, args=(n,)) for n in names * 5]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == [] and sorted(e["name"] for e in licenses.load_user()) == sorted(names)
    assert not list(licenses.USER_LICENSES.parent.glob(".user_licenses.*.tmp"))  # no temp files left behind
