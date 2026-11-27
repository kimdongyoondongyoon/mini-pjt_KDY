"""Live sources: winget table parsing, PyPI/npm license lookup (network faked), store-app summary."""
import json

from src import live_sources as L
from src import status, tools

WINGET = """   -    \\    |    /  ████  100%
이름                                장치 ID                              버전                사용 가능           원본
-----------------------------------------------------------------------------------------------------------------------
반디집                              Bandisoft.Bandizip                   6.25                7.47                winget
와콤 타블렛    \x06\x07꿸                Wacom.WacomTabletDriver              6.3.43-3            6.4.15-1            winget
Microsoft SQL Server 2012 Native C… Microsoft.SQLServer.2012.NativeClie… 11.3.6518.0         11.4.7001.0         winget
Zulu 8.33.0.1 (64-bit)              Azul.Zulu.8.JDK                      8.33.0.1            8.98.0.201          winget
Python Launcher                     Python.Launcher                      < 3.15.2            3.15.2              winget
17 업그레이드를 사용할 수 있습니다.
"""


def test_parse_winget_table():
    rows = {r["id"]: r for r in L.parse_winget_upgrade(WINGET)}
    assert rows["Bandisoft.Bandizip"] == {"name": "반디집", "id": "Bandisoft.Bandizip", "installed": "6.25",
                                          "available": "7.47", "source": "winget"}
    assert rows["Wacom.WacomTabletDriver"]["name"] == "와콤 타블렛"  # garbled console tail dropped
    assert rows["Microsoft.SQLServer.2012.NativeClie"]["name"] == "Microsoft SQL Server 2012 Native C"
    assert rows["Azul.Zulu.8.JDK"]["name"] == "Zulu 8.33.0.1 (64-bit)"  # dots in the name do not confuse the id
    assert rows["Python.Launcher"]["installed"] == "< 3.15.2"
    assert L.parse_winget_upgrade("no table here") == []


def test_winget_without_table_is_reported_unavailable(monkeypatch):
    class R:
        stdout = "Do you agree to all the source agreements terms? [Y] Yes  [N] No".encode()
    monkeypatch.setattr(L.subprocess, "run", lambda argv, **kw: R())
    rows, src = L.collect_winget()
    assert rows == [] and src["available"] is False


def test_spdx_from_pypi_fields():
    assert L.spdx_from_pypi({"license_expression": "MIT"}) == "MIT"
    assert L.spdx_from_pypi({"license": "BSD-3-Clause"}) == "BSD-3-Clause"
    long_text = "Copyright (c) 2024\nPermission is hereby granted..." * 3
    assert L.spdx_from_pypi({"license": long_text, "classifiers": [
        "License :: OSI Approved :: GNU Lesser General Public License v2 or later (LGPLv2+)"]}) == "LGPL-2.1"
    assert L.spdx_from_pypi({"classifiers": ["License :: OSI Approved :: GNU General Public License v3 (GPLv3)"]}) \
        == "GPL-3.0"
    assert L.spdx_from_pypi({"classifiers": []}) is None


def test_registry_lookup_validates_names_and_uses_cache(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(L, "PACKAGE_CACHE", tmp_path / "cache.json")
    monkeypatch.setattr(L, "_get_json", lambda url: calls.append(url) or {"info": {"license_expression": "MIT"}})
    assert L.lookup_registry("../../etc/passwd", "pypi") is None and calls == []  # never builds odd URLs
    assert L.lookup_registry("x?y=1", "npm") is None and calls == []
    first = L.lookup_registry("Flask", "pypi")
    second = L.lookup_registry("flask", "pypi")
    assert first["spdx"] == second["spdx"] == "MIT" and len(calls) == 1
    assert calls[0] == "https://pypi.org/pypi/Flask/json"


def test_registry_network_error_is_not_cached(monkeypatch, tmp_path):
    monkeypatch.setattr(L, "PACKAGE_CACHE", tmp_path / "cache.json")
    monkeypatch.setattr(L, "_get_json", lambda url: None)
    assert L.lookup_registry("requests", "pypi") is None
    assert not (tmp_path / "cache.json").exists()


def test_package_license_uses_registry_only_in_live_mode(monkeypatch):
    monkeypatch.setattr(L, "lookup_registry", lambda name, eco: {"package": name, "ecosystem": eco,
                                                                 "spdx": "AGPL-3.0-only", "source": "x"})
    monkeypatch.delenv("SNAPSHOT_SOURCE", raising=False)
    assert tools.lookup_package_license("somepkg")["policy_class"] == "unknown"  # eval mode: snapshot only
    monkeypatch.setenv("SNAPSHOT_SOURCE", "live")
    r = tools.lookup_package_license("somepkg")
    assert r["spdx"] == "AGPL-3.0-only" and r["policy_class"] == "banned"
    assert tools.lookup_package_license("requests")["spdx"] == "Apache-2.0"  # snapshot still wins when present


def test_store_apps_are_summarized_not_judged(monkeypatch, tmp_path):
    snap = status.load_snapshot()
    snap["sources"]["store_apps"] = {"available": True, "count": 3, "names": ["A", "B", "C"]}
    out = tools.scan_unused_programs(snap)["data"]
    assert out["store_apps"]["count"] == 3 and out["store_apps"]["status"] == "on_hold"
    assert len(out["programs"]) == len(snap["programs"])  # store apps are not added as programs
