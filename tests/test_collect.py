"""Stage 4: live collection (read-only) and the daily check. Real-PC tests skip when a source is unreadable."""
import glob
import json
import os
import struct
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src import collect, daily_check, jumplist, status


def _filetime(dt):
    return int((dt - collect.EPOCH_1601).total_seconds() * 10_000_000)


def fake_prefetch(exe="FOO.EXE", path="\\VOLUME{01d7-0000abcd}\\PROGRAM FILES\\FOO\\FOO.EXE", count=7, metrics=0x128):
    d = bytearray(0x200)
    struct.pack_into("<I4s", d, 0, 30, b"SCCA")
    d[0x10:0x10 + len(exe) * 2] = exe.encode("utf-16-le")
    struct.pack_into("<I", d, 0x54, metrics)
    strings = ("\\VOLUME{01-02}\\WINDOWS\\SYSTEM32\\NTDLL.DLL\0" + path + "\0").encode("utf-16-le")
    struct.pack_into("<II", d, 0x64, 0x200, len(strings))
    runs = [datetime(2026, 11, 20, tzinfo=timezone.utc), datetime(2026, 10, 1, tzinfo=timezone.utc)]
    struct.pack_into("<8Q", d, 0x80, *[_filetime(r) for r in runs], *[0] * 6)
    struct.pack_into("<I", d, 0xC8 if metrics == 0x128 else 0xD0, count)
    return bytes(d) + strings


def test_parse_prefetch_layout(monkeypatch):
    monkeypatch.setattr(collect, "_VOLUMES", {"serial:0000abcd": "C:"})
    p = collect.parse_prefetch(fake_prefetch())
    assert p["exe"] == "FOO.EXE" and p["run_count"] == 7
    assert p["path"] == r"C:\PROGRAM FILES\FOO\FOO.EXE"
    assert max(p["last_runs"]).date().isoformat() == "2026-11-20"
    assert collect.parse_prefetch(fake_prefetch(metrics=0x130, count=3))["run_count"] == 3


def test_parse_real_prefetch_if_readable():
    files = glob.glob(r"C:\Windows\Prefetch\*.pf")
    if not files:
        pytest.skip("Prefetch needs administrator rights")
    parsed = [collect.parse_prefetch(Path(f).read_bytes()) for f in files[:20]]
    assert all(Path(f).name.upper().startswith(p["exe"].upper()[:20]) for f, p in zip(files, parsed))
    assert any(p["run_count"] > 0 and p["last_runs"] for p in parsed)


def test_location_skips_installer_cache_and_walks_up_generic_dirs(tmp_path):
    exe = tmp_path / "Wacom" / "32" / "Remove.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    assert collect._location({"DisplayIcon": f"{exe},0"}) == str(tmp_path / "Wacom")
    assert collect._location({"InstallLocation": r"C:\ProgramData\Package Cache\{x}"}) is None


def test_usage_ignores_uninstallers_and_needs_a_folder():
    prog = {"location": r"C:\Program Files\Foo"}
    pf = [{"exe": "UNINS000.EXE", "path": r"C:\PROGRAM FILES\FOO\UNINS000.EXE",
           "last_runs": [datetime(2026, 11, 25, tzinfo=timezone.utc)], "run_count": 1},
          {"exe": "FOO.EXE", "path": r"C:\PROGRAM FILES\FOO\BIN\FOO.EXE",
           "last_runs": [datetime(2026, 1, 2, tzinfo=timezone.utc)], "run_count": 4},
          {"exe": "BAR.EXE", "path": r"C:\PROGRAM FILES\FOOBAR\BAR.EXE",
           "last_runs": [datetime(2026, 11, 26, tzinfo=timezone.utc)], "run_count": 9}]
    ev = collect.usage_for(prog, pf, [])
    assert ev[0]["exe"] == "FOO.EXE" and ev[0]["run_count"] == 4 and ev[0]["last_run"].startswith("2026-01-02")
    assert collect.usage_for({"location": None}, pf, []) == []
    assert collect.usage_for({"location": "C:\\"}, pf, []) == []  # a bare drive is not a program folder


def test_components_and_unmapped_are_never_unused():
    snap = {"as_of": "2026-11-26T12:00:00+09:00", "sources": {"prefetch": {"coverage_since": "2025-09-24"}}}
    for kind, why in (("component", "runtime/driver"), ("win32_unmapped", "exe location unknown")):
        st = status.program_status({"kind": kind, "install_date": "2020-01-01", "usage_evidence": []}, snap)
        assert st["status"] == "on_hold" and st["reason"] == "untrackable" and why in st["detail"]
    assert collect.COMPONENT_RE.search("Microsoft Visual C++ 2015-2022 Redistributable (x64)")
    assert collect.COMPONENT_RE.search("NVIDIA 그래픽 드라이버 560.94")
    assert not collect.COMPONENT_RE.search("Google Chrome")


def test_live_build_schema_and_masking():
    snap = collect.build()
    for k in ("as_of", "sources", "programs", "files", "user_licenses", "scan_scope"):
        assert k in snap
    text = json.dumps(snap, ensure_ascii=False)
    assert f"\\\\Users\\\\{collect.HOME.name}\\\\" not in text  # user name is masked everywhere
    r = status.compute_all(snap)  # the stage-1 status logic runs unchanged on live data
    assert sum(r["programs"]["counts"].values()) == len(snap["programs"])
    for f in snap["files"]:
        if not f["usage_evidence"]:
            assert status.file_status(f, snap)["status"] == "on_hold"  # no evidence -> never unused


def test_snapshot_source_switch(monkeypatch, tmp_path):
    live = tmp_path / "snapshot.json"
    live.write_text(json.dumps({"as_of": "x", "marker": "live"}), encoding="utf-8")
    monkeypatch.setattr(status, "LIVE_SNAPSHOT_PATH", live)
    monkeypatch.setenv("SNAPSHOT_SOURCE", "live")
    assert status.load_snapshot()["marker"] == "live"
    monkeypatch.delenv("SNAPSHOT_SOURCE")
    assert status.load_snapshot()["as_of"].startswith("2026-11-25")  # eval snapshot by default


def test_jumplist_rejects_non_cfb_and_reads_real_file():
    with pytest.raises(ValueError):
        jumplist.destlist(b"not a compound file at all")
    files = glob.glob(str(Path.home() / "AppData/Roaming/Microsoft/Windows/Recent/AutomaticDestinations/*"))
    if not files:
        pytest.skip("no jump lists on this PC")
    for f in files:
        for e in jumplist.destlist(Path(f).read_bytes()):
            assert isinstance(e["path"], str) and e["access_count"] >= 0


def test_daily_check_reports_only_new_items():
    snap = status.load_snapshot()  # eval snapshot: unused = 7-Zip, Bandizip; Acrobat Pro expires D-15
    first = daily_check.check(snap, [])
    assert first["new_unused"] == ["7-Zip", "반디집 (Bandizip) Professional"]
    again = daily_check.check(snap, first["unused"])
    assert again["new_unused"] == []
    title, body = daily_check.message(again)
    assert "Adobe Acrobat Pro" in body and "승인" in body
    assert daily_check.message({**again, "near_expiry": {}}) is None  # nothing new -> no notification


def test_notify_passes_text_by_env_without_shell(monkeypatch):
    seen = {}

    class R:
        returncode = 0
    monkeypatch.setattr(daily_check.subprocess, "run", lambda argv, **kw: seen.update(kw, argv=argv) or R())
    assert daily_check.notify("제목", "본문 $(rm -rf) ; 'x'")
    assert seen["shell"] is False and seen["env"]["STEWARD_BODY"] == "본문 $(rm -rf) ; 'x'"
    assert "본문" not in " ".join(seen["argv"])  # text never on the command line


def test_no_prefetch_means_untrackable_not_crash():
    snap = {"as_of": "2026-11-26T12:00:00+09:00", "sources": {"prefetch": {"available": False}}}
    st = status.program_status({"kind": "win32", "install_date": "2020-01-01", "usage_evidence": []}, snap)
    assert st["status"] == "on_hold" and "Prefetch unavailable" in st["detail"]
    recent = [{"source": "bam", "last_run": "2026-11-25T10:00:00+09:00"}]
    assert status.program_status({"kind": "win32", "install_date": "2020-01-01", "usage_evidence": recent},
                                 snap)["status"] == "in_use"


def test_component_with_old_record_is_never_unused():
    snap = {"as_of": "2026-11-26T12:00:00+09:00", "sources": {"prefetch": {"coverage_since": "2025-09-24"}}}
    old = [{"source": "prefetch", "last_run": "2025-10-01T10:00:00+09:00"}]
    st = status.program_status({"kind": "component", "install_date": "2020-01-01", "usage_evidence": old}, snap)
    assert st["status"] == "on_hold"


def test_volume_mapping_uses_real_serials(monkeypatch):
    monkeypatch.setattr(collect, "_VOLUMES", {"serial:5c50eb75": "C:", "serial:0000abcd": "D:",
                                              r"device:\device\harddiskvolume5": "D:"})
    assert collect._volume_to_drive(r"\VOLUME{01d7-0000abcd}\APPS\X.EXE") == r"D:\APPS\X.EXE"
    assert collect._volume_to_drive(r"\VOLUME{01d7-deadbeef}\X.EXE") is None  # unknown volume: no guess
    assert collect._device_to_drive(r"\Device\HarddiskVolume5\Apps\x.exe") == r"D:\Apps\x.exe"
    assert collect._device_to_drive(r"\Device\HarddiskVolume9\x.exe") is None


def test_bad_jump_list_does_not_stop_collection(monkeypatch, tmp_path):
    header = bytearray(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(512 - 8))
    struct.pack_into("<HH", header, 0x1E, 40, 6)  # absurd sector size
    with pytest.raises(ValueError):
        jumplist.destlist(bytes(header))
    struct.pack_into("<HH", header, 0x1E, 9, 6)
    struct.pack_into("<I", header, 0x30, 0xFFFFFFFE)  # empty directory chain
    bad = tmp_path / "bad.automaticDestinations-ms"
    bad.write_bytes(bytes(header))
    monkeypatch.setattr(collect.glob, "glob", lambda pattern: [str(bad)])
    assert collect.collect_jumplists() == {}


def test_pack_guid_matches_windows_installer():
    # Node.js product code and the packed name Windows Installer stores its components under
    assert collect.pack_guid("{7989E57E-52F7-45BE-9D87-E0C4C372752D}") == "E75E9897-7F25-EB54-D978-0E4C3C2757D2".replace("-", "")


def test_location_from_msi_components_icon_and_uninstaller(tmp_path, monkeypatch):
    def make(*parts):
        f = tmp_path.joinpath(*parts)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"")
        return str(f)
    code = "{5A1E3F39-0035-4C99-A962-157618AC8144}"
    msi = {collect.pack_guid(code): {make("Zulu", "zulu-8", "bin", "java.exe"), make("Zulu", "zulu-8", "bin", "jar.exe")}}
    # MSI package with an empty InstallLocation: the folder comes from its installed exe files
    assert collect._location({"InstallLocation": ""}, code, msi) == str(tmp_path / "Zulu" / "zulu-8")
    # a bundle finds its folder through hidden MSI parts of the same name
    hidden = [(code, {"DisplayName": "Zulu 8 Executables (64-bit)", "Publisher": "Azul"})]
    sib = collect._siblings("Zulu 8 (64-bit)", "Azul", hidden)
    assert sib == [code] and collect._location({}, "bundle", msi, sib) == str(tmp_path / "Zulu" / "zulu-8")
    assert collect._siblings("Zulu 8 (64-bit)", "Someone else", hidden) == []
    # an .ico kept in the program folder, and the program's own uninstaller, both point at it
    assert collect._location({"DisplayIcon": make("Meetora", "app", "web.ico")}) == str(tmp_path / "Meetora" / "app")
    uninst = make("DocShield", "DocShield_Uninstaller.exe")
    assert collect._location({"UninstallString": f'"{uninst}" /S'}) == str(tmp_path / "DocShield")
    assert collect._location({"UninstallString": "MsiExec.exe /I{x}"}) is None


def test_location_never_a_shared_root_or_system_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "PF"))
    exe = tmp_path / "PF" / "tool.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    assert collect._location({"DisplayIcon": str(exe)}) is None  # would map every program under Program Files
    assert collect._app_dir(r"C:\Windows\System32\notepad.exe") is None
    two = {str(exe.parent / "A" / "a.exe"), str(exe.parent / "B" / "b.exe")}
    for p in two:
        Path(p).parent.mkdir(parents=True, exist_ok=True)
        Path(p).write_bytes(b"")
    assert collect._common_dir(two) in {str(exe.parent / "A"), str(exe.parent / "B")}  # not Program Files itself


@pytest.mark.parametrize("name, publisher, location, kind", [
    ("Zulu 8.33.0.1 (64-bit)", "Azul Systems, Inc.", r"C:\Program Files\Zulu\zulu-8", "component"),  # Java runtime
    ("Node.js", "Node.js Foundation", r"C:\Program Files\nodejs", "component"),
    ("Python 3.14.8 (64-bit)", "Python Software Foundation", r"C:\Python314", "component"),
    ("Microsoft Windows Desktop Runtime - 8.0.10 (x86)", "Microsoft", "", "component"),
    ("AhnLab V3 Internet Security 9.0", "AhnLab, Inc.", r"C:\Program Files\AhnLab\V3IS90", "protected"),
    ("DocShield 5.20", "Example Security", r"C:\windows\DRM", "protected"),  # DRM agent, known by its folder
    ("Citrix Workspace 2402", "Citrix Systems, Inc.", "", "protected"),
    ("Microsoft Edge", "Microsoft Corporation", r"C:\Program Files (x86)\Microsoft\Edge", "win32"),  # removable app
    ("Microsoft OneDrive", "Microsoft Corporation", r"C:\Program Files\Microsoft OneDrive", "win32"),
    ("Dev-C++", "Bloodshed Software", r"C:\Program Files (x86)\Dev-Cpp", "win32"),
    ("JavaScript Toolkit", "x", r"C:\Tools\JST", "win32"),  # "Java" inside JavaScript is not a Java runtime
    ("Epic Pen", "TANK Studios LTD", "", "win32_unmapped"),
])
def test_program_kind_keeps_runtimes_and_company_agents_out_of_cleanup(name, publisher, location, kind):
    assert collect.program_kind(name, publisher, location) == kind


def test_protected_program_is_never_unused_even_without_any_record():
    snap = {"as_of": "2026-11-25T12:00:00+09:00", "sources": {"prefetch": {"coverage_since": "2025-01-01"}}}
    prog = {"name": "AhnLab V3", "kind": "protected", "install_date": "2024-01-01", "usage_evidence": []}
    st = status.program_status(prog, snap)
    assert st["status"] == "on_hold" and st["reason"] == "protected"
    assert status.program_status({**prog, "kind": "win32"}, snap)["status"] == "unused"  # same record, plain app


def test_cleanup_refuses_non_plain_programs_at_run_time(monkeypatch):
    from src import cleanup
    monkeypatch.setattr(cleanup, "find_uninstall_command", lambda n: pytest.fail("must not look up an uninstaller"))
    for kind in ("protected", "component", "win32_unmapped"):
        r = cleanup._program({"id": "program:x", "name": "x"}, "live", {"name": "x", "kind": kind}, "2026-11-25")
        assert r["status"] == "skipped" and r["reason"] == "protected program"


def test_folder_size_counts_files_and_skips_links(tmp_path):
    (tmp_path / "app" / "bin").mkdir(parents=True)
    (tmp_path / "app" / "a.exe").write_bytes(b"x" * 100)
    (tmp_path / "app" / "bin" / "b.dll").write_bytes(b"x" * 50)
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "big.bin").write_bytes(b"x" * 1000)
    try:
        os.symlink(tmp_path / "other", tmp_path / "app" / "link", target_is_directory=True)
    except OSError:
        pass  # no symlink rights on this machine: the count below still has to hold
    assert collect.folder_size(str(tmp_path / "app")) == 150
    assert collect.folder_size(str(tmp_path / "missing")) == 0
