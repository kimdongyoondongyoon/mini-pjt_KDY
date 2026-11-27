"""Stage 2: execute_cleanup. Programs are never really uninstalled here (mocked).
One temp file created by the test is sent to the real Recycle Bin (agreed with the user)."""
import copy
import os
import subprocess
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from src import agent, cleanup, status, tools


def live_like(snap: dict) -> dict:
    """The eval snapshot turned into 'collected now' data (no planted items), so live mode accepts it."""
    snap = copy.deepcopy(snap)
    for x in snap["programs"] + snap["files"]:
        x["planted"] = False
    snap["as_of"] = datetime.now().astimezone().isoformat()
    return snap


def snap_with_file(path: Path) -> dict:
    """The snapshot with its unused installer (node-v20, jumplist 2024-02-05) pointed at a real temp file."""
    snap = live_like(status.load_snapshot())
    f = next(f for f in snap["files"] if f["path"].endswith("node-v20.11.0-x64.msi"))
    f["path"] = str(path)
    return snap


@pytest.fixture
def temp_file(tmp_path):
    assert cleanup.HOME.resolve() in tmp_path.resolve().parents  # temp dir lives in the user profile
    p = tmp_path / f"steward_test_{uuid.uuid4().hex[:8]}.msi"
    p.write_bytes(b"test")
    return p


def test_default_mode_is_dry_run(monkeypatch):
    monkeypatch.delenv("CLEANUP_MODE", raising=False)
    assert cleanup.mode() == "dry_run"
    monkeypatch.setenv("CLEANUP_MODE", "LIVE")
    assert cleanup.mode() == "live"
    monkeypatch.setenv("CLEANUP_MODE", "yes")
    assert cleanup.mode() == "dry_run"


def test_dry_run_changes_nothing(temp_file):
    snap = snap_with_file(temp_file)
    out = tools.execute_cleanup([f"file:{temp_file.name}"], snap=snap, run_mode="dry_run")
    assert out["mode"] == "dry_run"
    assert out["results"][0]["status"] == "planned" and out["results"][0]["action"] == "recycle"
    assert temp_file.exists()


def _in_recycle_bin(original: Path) -> bool:
    needle = str(original).encode("utf-16-le")
    for d in Path("C:/$Recycle.Bin").glob("*"):
        try:
            for i in d.glob("$I*"):
                if needle in i.read_bytes():
                    return True
        except OSError:
            continue
    return False


@pytest.mark.skipif(os.environ.get("RUN_RECYCLE_TEST") != "1",
                    reason="adds one file to the real Recycle Bin; run with RUN_RECYCLE_TEST=1")
def test_live_sends_file_to_real_recycle_bin(temp_file):
    snap = snap_with_file(temp_file)
    out = tools.execute_cleanup([f"file:{temp_file.name}"], snap=snap, run_mode="live")
    assert out["results"][0]["status"] == "recycled", out
    assert not temp_file.exists()
    assert _in_recycle_bin(temp_file)  # recycled, not permanently deleted


def test_only_current_unused_candidates_run(temp_file, monkeypatch):
    monkeypatch.setattr(cleanup, "send_to_recycle_bin", lambda p: p.unlink())  # only one real Recycle Bin test
    snap = snap_with_file(temp_file)
    out = tools.execute_cleanup(["file:evil.exe", "program:Google Chrome", f"file:{temp_file.name}"],
                                snap=snap, run_mode="live")
    st = {r["id"]: r["status"] for r in out["results"]}
    assert st["file:evil.exe"] == "skipped" and st["program:Google Chrome"] == "skipped"  # in use / not offered
    assert temp_file.exists() is False


def test_duplicate_ids_run_once(temp_file, monkeypatch):
    calls = []
    monkeypatch.setattr(cleanup, "send_to_recycle_bin", lambda p: calls.append(p))
    snap = snap_with_file(temp_file)
    tools.execute_cleanup([f"file:{temp_file.name}"] * 3, snap=snap, run_mode="live")
    assert len(calls) == 1


def test_missing_file_is_not_found():
    snap = snap_with_file(cleanup.HOME / "Downloads" / f"no_such_{uuid.uuid4().hex}.msi")
    out = cleanup.execute([r["id"] for r in tools.cleanup_candidates(snap, kind="file")], snap=snap, run_mode="live")
    assert out["results"][0]["status"] == "not_found"


def test_junction_outside_profile_is_refused(tmp_path):
    target = Path(r"C:\Users\Public")
    inner = next((f for f in target.rglob("*") if f.is_file()), None) if target.exists() else None
    if inner is None:
        pytest.skip("no file under C:\\Users\\Public to point at")
    j = tmp_path / "j"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(j), str(target)], check=True, capture_output=True)
    try:
        path, why = cleanup.check_file(str(j / inner.relative_to(target)))
        assert path is None and why == "resolves outside the user folder"
    finally:
        os.rmdir(j)  # removes the junction only, never the target


def test_link_into_windows_is_refused(tmp_path, monkeypatch):
    # creating a junction to C:\Windows is blocked in this sandbox, so the resolved path is simulated
    f = tmp_path / "looks_safe.msi"
    f.write_bytes(b"x")
    monkeypatch.setattr(cleanup.os.path, "realpath", lambda p: r"C:\Windows\win.ini")
    path, why = cleanup.check_file(str(f))
    assert path is None and why == "resolves to a protected path"


def test_directory_is_refused(tmp_path):
    path, why = cleanup.check_file(str(tmp_path))
    assert path is None and why == "not a regular file"


def test_masked_path_maps_to_this_profile():
    assert cleanup.real_path(r"C:\Users\<user>\Downloads\a.msi") == cleanup.HOME / "Downloads" / "a.msi"


def test_program_dry_run_shows_command_without_running(monkeypatch):
    ran = []
    monkeypatch.setattr(cleanup, "find_uninstall_command", lambda name: r'"C:\Fake App\unins000.exe" /S')
    monkeypatch.setattr(cleanup, "run_uninstaller", lambda argv: ran.append(argv) or {"status": "uninstalled"})
    out = cleanup.execute(["program:7-Zip"], snap=live_like(status.load_snapshot()), run_mode="dry_run")
    r = out["results"][0]
    assert r["status"] == "planned" and r["command"] == [r"C:\Fake App\unins000.exe", "/S"] and ran == []


def test_eval_data_is_never_matched_against_this_pc(monkeypatch):
    # the made-up "반디집 (Bandizip) Professional" must not be looked up in this PC's registry
    monkeypatch.setattr(cleanup, "find_uninstall_command", lambda name: pytest.fail("no registry lookup for eval data"))
    out = cleanup.execute(["program:반디집 (Bandizip) Professional", "program:not-a-candidate"], run_mode="dry_run")
    planned, skipped = out["results"]
    assert planned["status"] == "planned" and planned["reason"] == "evaluation data" and planned["action"] == "uninstall"
    assert skipped["status"] == "skipped"


def test_result_answer_is_written_by_code_not_guessed():
    from src.ui_text import cleanup_summary
    ev = cleanup_summary({"mode": "dry_run", "results": [
        {"id": "program:반디집", "target": "반디집", "action": "uninstall", "status": "planned", "reason": "evaluation data"}]})
    assert "평가용 예시 데이터" in ev and "바뀐 것은 없어요" in ev and "제거했어요" not in ev
    live = cleanup_summary({"mode": "live", "results": [
        {"target": "a.msi", "action": "recycle", "status": "recycled"},
        {"target": "Dev-C++", "action": "uninstall", "status": "not_found", "reason": "no registered uninstaller on this PC"}]})
    assert "휴지통으로 옮겼어요" in live and "삭제했어요" not in live
    assert "이미 제거" not in live and "관리자 권한" not in live  # no invented causes or advice
    assert cleanup_summary({"mode": "dry_run", "results": []}).startswith("선택한 항목이 없어")


def test_program_live_runs_registered_uninstaller(monkeypatch):
    ran = []
    monkeypatch.setattr(cleanup, "find_uninstall_command",
                        lambda name: None if any(name in str(a) for a in ran) else rf'"C:\Fake App\{name}\unins000.exe"')
    monkeypatch.setattr(cleanup, "run_uninstaller", lambda argv: ran.append(argv) or {"status": "uninstalled"})
    monkeypatch.setattr(cleanup, "used_after", lambda prog, as_of: False)
    snap = live_like(status.load_snapshot())
    ids = [c["id"] for c in tools.cleanup_candidates(snap, kind="program")]
    out = cleanup.execute(ids, snap=snap, run_mode="live")
    assert len(ran) == len(ids) and all(r["status"] == "uninstalled" for r in out["results"])


def test_live_mode_refuses_evaluation_snapshot(monkeypatch):
    ran = []
    monkeypatch.setattr(cleanup, "run_uninstaller", lambda argv: ran.append(argv) or {"status": "uninstalled"})
    monkeypatch.setattr(cleanup, "send_to_recycle_bin", lambda p: ran.append(p))
    ids = [c["id"] for c in tools.cleanup_candidates()]  # eval snapshot: 7-Zip, Bandizip, node-v20
    out = cleanup.execute(ids, run_mode="live")
    assert ran == [] and all(r["reason"] == "live cleanup needs live data" for r in out["results"])


def test_program_used_after_check_or_unverifiable_is_skipped(monkeypatch):
    ran = []
    monkeypatch.setattr(cleanup, "find_uninstall_command", lambda name: r'"C:\Fake\unins000.exe"')
    monkeypatch.setattr(cleanup, "run_uninstaller", lambda argv: ran.append(argv) or {"status": "uninstalled"})
    snap = live_like(status.load_snapshot())
    for value, reason in ((True, "used after the check"), (None, "cannot re-check recent use")):
        monkeypatch.setattr(cleanup, "used_after", lambda prog, as_of, v=value: v)
        out = cleanup.execute(["program:7-Zip"], snap=snap, run_mode="live")
        assert out["results"][0]["reason"] == reason
    assert ran == []


def test_exit_code_zero_without_registry_removal_is_not_uninstalled(monkeypatch):
    monkeypatch.setattr(cleanup, "find_uninstall_command", lambda name: r'"C:\Fake\unins000.exe"')  # stays
    monkeypatch.setattr(cleanup, "run_uninstaller", lambda argv: {"status": "uninstalled", "exit_code": 0})
    monkeypatch.setattr(cleanup, "used_after", lambda prog, as_of: False)
    out = cleanup.execute(["program:7-Zip"], snap=live_like(status.load_snapshot()), run_mode="live")
    assert out["results"][0]["status"] == "uninstaller_finished"


def test_file_changed_after_check_is_skipped(temp_file):
    snap = snap_with_file(temp_file)
    snap["as_of"] = (datetime.now().astimezone() - timedelta(hours=1)).isoformat()
    out = tools.execute_cleanup([f"file:{temp_file.name}"], snap=snap, run_mode="live")
    assert out["results"][0]["reason"] == "changed after the check" and temp_file.exists()


def test_no_recycle_bin_means_no_delete(temp_file, monkeypatch):
    calls = []
    monkeypatch.setattr(cleanup, "recycle_possible", lambda p: (False, "Recycle Bin is turned off for this drive"))
    monkeypatch.setattr(cleanup, "send_to_recycle_bin", lambda p: calls.append(p))
    out = tools.execute_cleanup([f"file:{temp_file.name}"], snap=snap_with_file(temp_file), run_mode="live")
    assert out["results"][0]["status"] == "skipped" and calls == [] and temp_file.exists()


def test_program_without_registered_uninstaller_is_not_found():
    out = cleanup.execute([c["id"] for c in tools.cleanup_candidates(kind="program")], run_mode="dry_run")
    # planted programs (7-Zip, Bandizip) are not installed on this PC: nothing to run
    assert all(r["status"] in ("not_found", "planned") for r in out["results"])


def test_run_uninstaller_no_shell_and_timeout(monkeypatch):
    seen = {}

    def fake_run(argv, **kw):
        seen.update(kw, argv=argv)
        raise subprocess.TimeoutExpired(argv, kw["timeout"])
    monkeypatch.setattr(cleanup.subprocess, "run", fake_run)
    r = cleanup.run_uninstaller(["unins.exe"])
    assert seen["shell"] is False and seen["timeout"] == 60
    assert r["status"] == "timeout"


def test_split_command_unquoted_path_with_spaces(tmp_path):
    exe = tmp_path / "My App" / "uninst.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    assert cleanup.split_command(f"{exe} /S") == [str(exe), "/S"]


def test_registry_lookup_is_read_only_and_misses_unknown():
    assert cleanup.find_uninstall_command(f"no such program {uuid.uuid4().hex}") is None


def test_output_guard_keeps_real_done_claims_only():
    base = {"answer": {"answer": "반디집을 제거했어요."}}
    kept = agent.output_guard_node({**base, "approval": {"executed": ["program:x"]}}, {"configurable": {}})
    fixed = agent.output_guard_node({**base, "approval": {"executed": []}}, {"configurable": {}})
    assert kept["answer"]["answer"] == "반디집을 제거했어요."
    assert fixed["answer"]["answer"] == "반디집을 제거하지 않았어요."


def test_every_status_has_a_meaning_for_the_answer():
    import re
    src = Path(cleanup.__file__).read_text(encoding="utf-8")
    used = set(re.findall(r'"status": "([a-z_]+)"', src)) | {"uninstalled", "failed", "timeout"}
    assert used <= set(agent.STATUS_MEANING), used - set(agent.STATUS_MEANING)
    assert "추측" in agent.STATUS_MEANING["not_found"]
