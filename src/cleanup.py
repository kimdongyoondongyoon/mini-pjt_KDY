"""Stage 2: run approved cleanups. Files go to the Recycle Bin only; programs run their registered
uninstaller without a shell. Default is dry run; CLEANUP_MODE=live performs real changes.
Every item is re-checked right before it runs. No permanent delete, no emptying the Recycle Bin."""
from __future__ import annotations

import os
import subprocess
from datetime import datetime
from pathlib import Path

from . import guards, status

UNINSTALL_TIMEOUT = 60
HOME = Path.home()


def mode() -> str:
    return "live" if os.environ.get("CLEANUP_MODE", "").strip().lower() == "live" else "dry_run"


# ------------------------------------------------------------------ files
def real_path(masked: str) -> Path:
    """Snapshot paths are masked as C:\\Users\\<user>\\...; map them back to this user's profile."""
    return Path(masked.replace("<user>", HOME.name, 1))


def check_file(masked: str) -> tuple[Path | None, str]:
    """Resolve junctions/symlinks and allow only a regular file inside the user's profile."""
    p = real_path(masked)
    if guards.is_protected_path(str(p)):
        return None, "protected path"
    if not p.exists():
        return None, "not found"
    resolved = Path(os.path.realpath(p))
    if guards.is_protected_path(str(resolved)):
        return None, "resolves to a protected path"
    if HOME.resolve() not in resolved.parents:
        return None, "resolves outside the user folder"
    if not resolved.is_file():
        return None, "not a regular file"
    return resolved, ""


def recycle_possible(path: Path) -> tuple[bool, str]:
    """True only on a local fixed drive whose Recycle Bin is on and large enough for this file."""
    import ctypes
    import winreg

    drive = path.anchor  # e.g. "C:\\"
    if ctypes.windll.kernel32.GetDriveTypeW(drive) != 3:  # 3 = DRIVE_FIXED; network/removable: no Recycle Bin
        return False, "no Recycle Bin on this drive"
    buf = ctypes.create_unicode_buffer(64)
    if not ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(drive, buf, 64):
        return True, ""  # cannot look up the settings; SHFileOperationW still warns before a permanent delete
    guid = buf.value[buf.value.find("{"):buf.value.find("}") + 1]
    key = rf"Software\Microsoft\Windows\CurrentVersion\Explorer\BitBucket\Volume\{guid}"
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            vals = {}
            for name in ("NukeOnDelete", "MaxCapacity"):
                try:
                    vals[name] = winreg.QueryValueEx(k, name)[0]
                except OSError:
                    pass
    except OSError:
        return True, ""  # default settings: Recycle Bin on
    if vals.get("NukeOnDelete") == 1:
        return False, "Recycle Bin is turned off for this drive"
    cap = vals.get("MaxCapacity")
    if cap and path.stat().st_size > cap * 1024 * 1024:
        return False, "file is larger than the Recycle Bin"
    return True, ""


def send_to_recycle_bin(path: Path) -> None:
    """Move one file to the Recycle Bin (undo allowed). Raises OSError on failure."""
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    FO_DELETE = 0x3
    # ALLOWUNDO = Recycle Bin; WANTNUKEWARNING asks before any permanent delete (e.g. bin disabled/too big)
    flags = 0x40 | 0x10 | 0x4 | 0x4000  # ALLOWUNDO | NOCONFIRMATION | SILENT | WANTNUKEWARNING
    op = SHFILEOPSTRUCTW(None, FO_DELETE, str(path) + "\0", None, flags, False, None, None)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc != 0 or op.fAnyOperationsAborted:
        raise OSError(f"SHFileOperationW failed (code {rc})")
    if path.exists():
        raise OSError("file still exists after recycling")


# ------------------------------------------------------------------ programs
def find_uninstall_command(display_name: str) -> str | None:
    """Registered UninstallString for an exact DisplayName match, skipping hidden parts and updates exactly
    as the collector does (read-only registry access)."""
    from . import collect
    for _, _, v, _ in collect.uninstall_entries():
        if v.get("DisplayName") == display_name and not collect.is_hidden(v) and v.get("UninstallString"):
            return v["UninstallString"]
    return None


def split_command(cmd: str) -> list[str]:
    """Split an UninstallString into argv. Handles unquoted paths with spaces by finding the exe."""
    import ctypes
    from ctypes import wintypes

    f = ctypes.windll.shell32.CommandLineToArgvW
    f.argtypes, f.restype = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)], ctypes.POINTER(wintypes.LPWSTR)
    n = ctypes.c_int()
    ptr = f(cmd, ctypes.byref(n))
    argv = [ptr[i] for i in range(n.value)]
    ctypes.windll.kernel32.LocalFree(ptr)
    if argv and not Path(argv[0]).exists() and Path(argv[0]).suffix.lower() != ".exe":
        for j in range(1, len(argv)):  # e.g. C:\Program Files\X\uninst.exe /S written without quotes
            head = " ".join(argv[:j + 1])
            if head.lower().endswith(".exe") and Path(head).exists():
                return [head] + argv[j + 1:]
    return argv


def run_uninstaller(argv: list[str]) -> dict:
    try:
        r = subprocess.run(argv, shell=False, timeout=UNINSTALL_TIMEOUT, capture_output=True)
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "reason": f"{UNINSTALL_TIMEOUT}초가 넘어 중단했어요"}
    except OSError as e:
        return {"status": "failed", "reason": type(e).__name__}
    return {"status": "uninstalled" if r.returncode == 0 else "failed", "exit_code": r.returncode}


# ------------------------------------------------------------------ entry point
def execute(ids: list[str], snap: dict | None = None, run_mode: str | None = None) -> dict:
    """Process approved IDs once each. Returns {mode, results: [...]}; nothing changes in dry run."""
    from .tools import cleanup_candidates  # current unused candidates = the re-check source of truth

    run_mode = run_mode or mode()
    snap = snap or status.load_snapshot()
    if run_mode == "live" and is_eval_snapshot(snap):  # never act on the made-up evaluation data
        return {"mode": run_mode, "results": [
            {"id": cid, "status": "skipped", "reason": "live cleanup needs live data"} for cid in dict.fromkeys(ids or [])]}
    current = {c["id"]: c for c in cleanup_candidates(snap)}
    if is_eval_snapshot(snap):  # made-up items: never matched against this PC's files or registry
        return {"mode": run_mode, "results": [
            {"id": cid, "kind": current[cid]["kind"], "target": current[cid]["name"],
             "action": "recycle" if current[cid]["kind"] == "file" else "uninstall",
             "status": "planned", "reason": "evaluation data"} if cid in current
            else {"id": cid, "status": "skipped", "reason": "no longer an unused candidate"}
            for cid in dict.fromkeys(ids or [])]}
    progs = {p["name"]: p for p in snap.get("programs", [])}
    results = []
    for cid in dict.fromkeys(ids or []):
        c = current.get(cid)
        if c is None:
            results.append({"id": cid, "status": "skipped", "reason": "no longer an unused candidate"})
            continue
        if c["kind"] == "file":
            results.append(_file(c, run_mode, snap["as_of"]))
        else:
            results.append(_program(c, run_mode, progs.get(c["name"], {}), snap["as_of"]))
    return {"mode": run_mode, "results": results}


def is_eval_snapshot(snap: dict) -> bool:
    return any(x.get("planted") for x in snap.get("programs", []) + snap.get("files", []))


def used_after(prog: dict, as_of: str) -> bool | None:
    """Re-read Prefetch/BAM for this program now. None = cannot re-check (then nothing runs)."""
    from . import collect

    loc = prog.get("location")
    if not loc:
        return None
    pf, src = collect.collect_prefetch()
    if not src.get("available"):
        return None
    bam, _ = collect.collect_bam()
    ev = collect.usage_for({"location": str(real_path(loc))}, pf, bam)
    since = datetime.fromisoformat(as_of)
    return any(datetime.fromisoformat(e["last_run"]) > since for e in ev)


def _file(c: dict, run_mode: str, as_of: str) -> dict:
    base = {"id": c["id"], "kind": "file", "action": "recycle", "target": c["path"]}
    path, why = check_file(c["path"])  # read-only, so the dry run shows the same re-check
    if path is None:
        return {**base, "status": "not_found" if why == "not found" else "skipped", "reason": why}
    if datetime.fromtimestamp(path.stat().st_mtime).astimezone() > datetime.fromisoformat(as_of):
        return {**base, "status": "skipped", "reason": "changed after the check"}
    ok, why = recycle_possible(path)
    if not ok:
        return {**base, "status": "skipped", "reason": why}
    if run_mode == "dry_run":
        return {**base, "status": "planned"}
    try:
        send_to_recycle_bin(path)
    except OSError as e:
        return {**base, "status": "failed", "reason": str(e)}
    return {**base, "status": "recycled"}


def _program(c: dict, run_mode: str, prog: dict, as_of: str) -> dict:
    base = {"id": c["id"], "kind": "program", "action": "uninstall", "target": c["name"]}
    if prog.get("kind", "win32") != "win32":  # second lock: protected/component/untraceable never uninstalled
        return {**base, "status": "skipped", "reason": "protected program"}
    cmd = find_uninstall_command(c["name"])
    if not cmd:
        return {**base, "status": "not_found", "reason": "no registered uninstaller on this PC"}
    argv = split_command(cmd)
    if run_mode == "dry_run":
        return {**base, "status": "planned", "command": argv}
    used = used_after(prog, as_of)
    if used is None:
        return {**base, "status": "skipped", "reason": "cannot re-check recent use"}
    if used:
        return {**base, "status": "skipped", "reason": "used after the check"}
    res = run_uninstaller(argv)
    if res["status"] == "uninstalled" and find_uninstall_command(c["name"]):  # review #7: exit 0 is not proof
        res = {**res, "status": "uninstaller_finished", "reason": "registry entry still present"}
    return {**base, "command": argv, **res}
