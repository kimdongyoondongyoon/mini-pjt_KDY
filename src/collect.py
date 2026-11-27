"""Stage 4: live collection on this PC, read-only. Builds data/live/snapshot.json in the same
schema as the evaluation snapshot, so every tool and the status logic work unchanged.

Sources: installed programs (registry Uninstall keys), Prefetch (Win10+ MAM/Xpress-Huffman, parsed
here), BAM (registry), Downloads folder files + Recent items (.lnk), last-access setting.
Run: python -B -m src.collect   (needs admin for Prefetch; without it Prefetch is reported unavailable)"""
from __future__ import annotations

import ctypes
import glob
import json
import os
import re
import struct
from ctypes import wintypes
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .middleware import mask_user_path

ROOT = Path(__file__).resolve().parent.parent
LIVE_DIR = ROOT / "data" / "live"
LIVE_SNAPSHOT = LIVE_DIR / "snapshot.json"
USER_LICENSES = LIVE_DIR / "user_licenses.json"
PREFETCH_DIR = Path(r"C:\Windows\Prefetch")
HOME = Path.home()
KST = timezone(timedelta(hours=9))
INSTALLER_EXT = (".msi", ".exe", ".msix", ".appx")
ARCHIVE_EXT = (".zip", ".7z", ".rar", ".tar", ".gz")
EPOCH_1601 = datetime(1601, 1, 1, tzinfo=timezone.utc)


def filetime(v: int) -> datetime | None:
    return EPOCH_1601 + timedelta(microseconds=v // 10) if v > 0 else None


def iso(dt: datetime | None) -> str | None:
    return dt.astimezone(KST).isoformat(timespec="seconds") if dt else None


# ------------------------------------------------------------------ Prefetch
def _decompress_mam(raw: bytes) -> bytes:
    size = struct.unpack_from("<I", raw, 4)[0]
    nt = ctypes.windll.ntdll
    ws, fs = wintypes.ULONG(), wintypes.ULONG()
    nt.RtlGetCompressionWorkSpaceSize(4, ctypes.byref(ws), ctypes.byref(fs))  # 4 = XPRESS_HUFF
    work, out, final = ctypes.create_string_buffer(ws.value), ctypes.create_string_buffer(size), wintypes.ULONG()
    rc = nt.RtlDecompressBufferEx(4, out, size, ctypes.c_char_p(raw[8:]), len(raw) - 8, ctypes.byref(final), work)
    if rc != 0:
        raise ValueError(f"RtlDecompressBufferEx failed: {rc:#x}")
    return out.raw[:final.value]


def parse_prefetch(raw: bytes) -> dict:
    """Return {exe, path, last_runs[], run_count} from one .pf file (versions 30/31)."""
    d = _decompress_mam(raw) if raw[:3] == b"MAM" else raw
    ver = struct.unpack_from("<I", d, 0)[0]
    if d[4:8] != b"SCCA" or ver not in (30, 31):
        raise ValueError(f"unsupported prefetch version {ver}")
    exe = d[0x10:0x10 + 60].decode("utf-16-le").split("\0")[0]
    metrics_off = struct.unpack_from("<I", d, 0x54)[0]
    count_off = 0xC8 if metrics_off == 0x128 else 0xD0  # header variant decides where the run count sits
    runs = [filetime(t) for t in struct.unpack_from("<8Q", d, 0x80)]
    so, ss = struct.unpack_from("<II", d, 0x64)
    strings = d[so:so + ss].decode("utf-16-le", errors="ignore").split("\0")
    path = next((s for s in strings if s.upper().endswith("\\" + exe.upper())), None)
    return {"exe": exe, "path": _volume_to_drive(path) if path else None,
            "last_runs": [r for r in runs if r], "run_count": struct.unpack_from("<I", d, count_off)[0]}


_VOLUMES: dict | None = None


def _volumes() -> dict:
    """{'serial:<8 hex>': 'D:', 'device:\\device\\harddiskvolume3': 'C:'} for every drive letter."""
    global _VOLUMES
    if _VOLUMES is None:
        k32, out = ctypes.windll.kernel32, {}
        for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
            root = f"{letter}:\\"
            serial = wintypes.DWORD()
            if k32.GetVolumeInformationW(root, None, 0, ctypes.byref(serial), None, None, None, 0):
                out[f"serial:{serial.value:08x}"] = f"{letter}:"
            buf = ctypes.create_unicode_buffer(260)
            if k32.QueryDosDeviceW(f"{letter}:", buf, 260):
                out[f"device:{buf.value.lower()}"] = f"{letter}:"
        _VOLUMES = out
    return _VOLUMES


def _volume_to_drive(p: str) -> str | None:
    """\\VOLUME{<created>-<serial>}\\... -> X:\\...; None when the volume is not mounted now."""
    m = re.match(r"^\\VOLUME\{[0-9a-f]+-([0-9a-f]{8})\}", p, re.I)
    if not m:
        return None if p.upper().startswith("\\VOLUME{") else p
    drive = _volumes().get(f"serial:{m.group(1).lower()}")
    return drive + p[m.end():] if drive else None


def _device_to_drive(p: str) -> str | None:
    m = re.match(r"^(\\Device\\HarddiskVolume\d+)", p, re.I)
    if not m:
        return p
    drive = _volumes().get(f"device:{m.group(1).lower()}")
    return drive + p[m.end():] if drive else None


def collect_prefetch() -> tuple[list[dict], dict]:
    files = glob.glob(str(PREFETCH_DIR / "*.pf"))
    if not files:
        return [], {"available": False, "note": "Prefetch not readable (run as administrator)"}
    out = []
    for f in files:
        try:
            out.append(parse_prefetch(Path(f).read_bytes()))
        except (OSError, ValueError, struct.error):
            continue
    oldest = min(datetime.fromtimestamp(os.path.getctime(f), tz=timezone.utc) for f in files)
    return out, {"available": True, "coverage_since": oldest.astimezone(KST).date().isoformat(),
                 "note": f"{len(out)} prefetch files parsed; coverage = oldest prefetch file"}


# ------------------------------------------------------------------ registry
def _reg_values(key) -> dict:
    import winreg
    vals, i = {}, 0
    while True:
        try:
            name, val, _ = winreg.EnumValue(key, i)
        except OSError:
            return vals
        vals[name] = val
        i += 1


def collect_bam() -> tuple[list[dict], dict]:
    import winreg
    out, oldest = [], None
    base = r"SYSTEM\CurrentControlSet\Services\bam\State\UserSettings"
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base)
    except OSError:
        return [], {"available": False, "note": "BAM not readable"}
    with root:
        for i in range(winreg.QueryInfoKey(root)[0]):
            sid = winreg.EnumKey(root, i)
            if not sid.startswith("S-1-5-21-"):  # real user accounts only
                continue
            with winreg.OpenKey(root, sid) as k:
                for name, val in _reg_values(k).items():
                    if isinstance(val, bytes) and len(val) >= 8 and name.lower().endswith(".exe"):
                        t = filetime(struct.unpack_from("<Q", val)[0])
                        if t:
                            path = _device_to_drive(name)
                            if path:
                                out.append({"path": path, "last_run": t})
                            oldest = t if oldest is None or t < oldest else oldest
    return out, {"available": bool(out), "coverage_since": oldest.astimezone(KST).date().isoformat() if oldest else None,
                 "note": "BAM keeps only recent days"}


_UNINSTALL_KEYS = [
    ("HKEY_LOCAL_MACHINE", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", "machine"),
    ("HKEY_LOCAL_MACHINE", r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall", "machine"),
    ("HKEY_CURRENT_USER", r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", "user"),
]


def uninstall_entries():
    """Every Uninstall registry entry as (scope, key name, values, key time); read-only. The collector and
    the uninstaller (src.cleanup) both read entries through here, so they agree on what counts."""
    import winreg
    for hive, key, scope in _UNINSTALL_KEYS:
        try:
            root = winreg.OpenKey(getattr(winreg, hive), key)
        except OSError:
            continue
        with root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                try:
                    keyname = winreg.EnumKey(root, i)
                    with winreg.OpenKey(root, keyname) as sub:
                        yield scope, keyname, _reg_values(sub), filetime(winreg.QueryInfoKey(sub)[2])
                except OSError:
                    continue


def is_hidden(v: dict) -> bool:
    """Parts and updates that are not programs of their own (Settings > Apps hides them too)."""
    return (v.get("SystemComponent") == 1 or bool(v.get("ParentKeyName"))
            or v.get("ReleaseType") in ("Update", "Hotfix", "Security Update"))


def collect_installed() -> list[dict]:
    entries = list(uninstall_entries())
    msi = msi_exe_paths()
    # hidden Windows Installer parts (e.g. "Python 3.14.8 Executables (64-bit)") of a visible bundle
    hidden = [(k, v) for _, k, v, _ in entries if v.get("DisplayName") and v.get("SystemComponent") == 1]
    seen, out = set(), []
    for scope, keyname, v, modified in entries:
        name = v.get("DisplayName")
        if not name or is_hidden(v) or name in seen:
            continue
        seen.add(name)
        inst = str(v.get("InstallDate") or "")
        install_date = (f"{inst[:4]}-{inst[4:6]}-{inst[6:8]}" if re.fullmatch(r"\d{8}", inst)
                        else modified.astimezone(KST).date().isoformat() if modified else None)
        out.append({"name": name, "publisher": v.get("Publisher"), "version": v.get("DisplayVersion"),
                    "install_date": install_date, "install_scope": scope,
                    "location": _location(v, keyname, msi, _siblings(name, v.get("Publisher"), hidden)),
                    "uninstall_command": "<registered UninstallString>",
                    # installer-reported size in KB; missing or 0 means unknown, never guessed
                    "size_bytes": v["EstimatedSize"] * 1024 if isinstance(v.get("EstimatedSize"), int) and v["EstimatedSize"] > 0 else None,
                    "install_date_source": "InstallDate" if re.fullmatch(r"\d{8}", inst) else "registry key time"})
    return out


def folder_size(path: str) -> int:
    """Bytes of the files under one program folder; links and junctions are not followed (read-only)."""
    total, stack = 0, [path]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    if e.is_symlink() or e.is_junction():
                        continue
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    else:
                        total += e.stat(follow_symlinks=False).st_size
        except OSError:
            continue
    return total


def pack_guid(guid: str) -> str:
    """Windows Installer's packed form of a product code: {7989E57E-52F7-...} -> E75E9897..."""
    g = guid.strip().strip("{}").replace("-", "").upper()
    return g[:8][::-1] + g[8:12][::-1] + g[12:16][::-1] + "".join(g[i:i + 2][::-1] for i in range(16, 32, 2))


def msi_exe_paths() -> dict[str, set[str]]:
    """Packed product code -> exe files Windows Installer installed for it (component key paths).
    Read-only registry scan of Installer\\UserData; MSI packages often leave InstallLocation empty."""
    import winreg
    out: dict[str, set[str]] = {}
    try:
        ud = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Installer\UserData")
    except OSError:
        return out
    with ud:
        for i in range(winreg.QueryInfoKey(ud)[0]):
            try:
                comps = winreg.OpenKey(ud, winreg.EnumKey(ud, i) + r"\Components")
            except OSError:
                continue
            with comps:
                for j in range(winreg.QueryInfoKey(comps)[0]):
                    try:
                        with winreg.OpenKey(comps, winreg.EnumKey(comps, j)) as c:
                            for k in range(winreg.QueryInfoKey(c)[1]):
                                product, path, _ = winreg.EnumValue(c, k)
                                if isinstance(path, str) and path.lower().endswith(".exe"):
                                    out.setdefault(product.upper(), set()).add(path)
                    except OSError:
                        continue
    return out


def _siblings(name: str, publisher, hidden: list[tuple[str, dict]]) -> list[str]:
    """Product codes of hidden MSI parts named like this bundle, from the same publisher."""
    stem = re.sub(r"\s*\((32|64)-bit\)\s*$", "", name).strip()
    return [k for k, v in hidden if v.get("Publisher") == publisher and k.startswith("{")
            and str(v["DisplayName"]).startswith(stem + " ")]


_NOT_APP_DIR = re.compile(r"\\(package cache|installer\d*|\$patchcache\$)(\\|$)|^c:\\windows\\installer", re.I)
_GENERIC_DIR = re.compile(r"^(bin|x64|x86|32|64|amd64|win32|win64)$", re.I)
# libraries and system parts are never "run" by the user, so no run record does not mean unused
COMPONENT_RE = re.compile(
    r"redistributable|runtime|런타임|\bsdk\b|software development kit|driver|드라이버|language pack|언어 팩"
    r"|native client|localdb|\bclr\b|update for|rollback|health tools|help viewer|도움말 뷰어|add-?on\b"
    r"|launcher|visual studio installer"
    # language runtimes other programs may run on: removing one can break them
    r"|\bjdk\b|\bjre\b|openjdk|\bzulu\b|corretto|temurin|\bjava\b(?!\s*script)|node\.js|^python \d|\.net\b|dotnet"
    r"|webview2|directx|framework", re.I)
# security, DRM, VPN and device-management agents: company software whose removal breaks security
# policy, so it is never offered for removal, whatever its run record says. Ordinary apps that
# ship with Windows (Edge, OneDrive) are not here: removing them does not break the system.
PROTECTED_RE = re.compile(
    r"antivirus|anti-virus|백신|internet security|endpoint|\bdrm\b|pcdrm|\bdlp\b|\bvpn\b|보안|security agent"
    r"|\bagent\b|에이전트|device management|mdm\b|remote support|원격 지원|ahnlab|\bv3\b|citrix", re.I)


def program_kind(name: str, publisher: str | None, location: str | None) -> str:
    """protected > component > win32 (exe folder known) > win32_unmapped (usage cannot be traced)."""
    if PROTECTED_RE.search(" ".join(x for x in (name, publisher or "", location or "") if x)):
        return "protected"
    if COMPONENT_RE.search(name):
        return "component"
    return "win32" if location else "win32_unmapped"


_SYSTEM_DIR = re.compile(r"^[a-z]:\\windows(\\(system32|syswow64|winsxs)(\\.*)?)?\\?$", re.I)
_UNINSTALL_EXE = re.compile(r'^\s*"?([a-z]:\\[^"]+?\.exe)', re.I)


def _app_dir(file_path: str) -> Path | None:
    """The program folder for one of its files: walks up out of bin/x64-style folders; never an
    installer cache, the Windows folder itself or System32."""
    if not file_path or _NOT_APP_DIR.search(file_path) or not Path(file_path).exists():
        return None
    d = Path(file_path).parent
    while _GENERIC_DIR.match(d.name) and d.parent != d:  # e.g. ...\Wacom\32\x.exe -> ...\Wacom
        d = d.parent
    return None if _SYSTEM_DIR.match(str(d)) or d.parent == d or _is_shared_root(d) else d


def _is_shared_root(d: Path) -> bool:
    """Folders many programs share; one of them is never "the program's folder"."""
    roots = (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
             os.environ.get("ProgramData", r"C:\ProgramData"), HOME, HOME / "AppData" / "Local",
             HOME / "AppData" / "Local" / "Programs", HOME / "AppData" / "Roaming",
             os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Common Files"),
             os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Common Files"))
    return str(d).lower().rstrip("\\") in {str(r).lower().rstrip("\\") for r in roots}


def _common_dir(exes) -> str | None:
    """One folder for a product's exe files: their common folder, unless that is only a shared
    root such as Program Files; then the folder holding most of them."""
    dirs = [d for d in (_app_dir(e) for e in sorted(exes)) if d]
    if not dirs:
        return None
    try:
        common = Path(os.path.commonpath([str(d) for d in dirs]))
    except ValueError:  # different drives
        common = None
    if common and common.parent != common and not _is_shared_root(common):
        return str(common)
    return str(max(set(dirs), key=dirs.count))


def _location(v: dict, keyname: str = "", msi: dict | None = None, siblings=()) -> str | None:
    """Folder that holds the program's own exe files; installer caches do not count.
    Tried in order of how directly the registry says it."""
    loc = (v.get("InstallLocation") or "").strip().strip('"')
    if loc and Path(loc).is_dir() and not _NOT_APP_DIR.search(loc):
        return loc
    icon = (v.get("DisplayIcon") or "").split(",")[0].strip().strip('"')
    d = _app_dir(icon)  # any icon file: an .exe, or an .ico kept in the program folder
    if d:
        return str(d)
    msi = msi or {}
    for code in ([keyname] if keyname.startswith("{") else []) + list(siblings):
        found = _common_dir(msi.get(pack_guid(code), ()))
        if found:
            return found
    m = _UNINSTALL_EXE.match(str(v.get("UninstallString") or ""))  # the program's own uninstaller
    if m and not m.group(1).lower().endswith("msiexec.exe"):
        d = _app_dir(m.group(1))
        if d:
            return str(d)
    return None


# ------------------------------------------------------------------ mapping programs to usage
def _under(path: str, folder: str) -> bool:
    p, f = path.lower().replace("/", "\\"), folder.lower().replace("/", "\\").rstrip("\\") + "\\"
    return p.startswith(f)


# running the uninstaller/setup is not using the program
_MAINT_EXE = re.compile(r"^(unins|uninst|uninstall|remove|setup|install|update|updater)[\w.-]*\.exe$", re.I)


def usage_for(prog: dict, prefetch: list[dict], bam: list[dict]) -> list[dict]:
    loc = prog.get("location")
    if not loc or Path(loc).anchor.lower() == loc.lower().rstrip("\\") + "\\":  # no folder or a bare drive
        return []
    ev = []
    pf = [p for p in prefetch if p["path"] and p["last_runs"] and _under(p["path"], loc)
          and not _MAINT_EXE.match(p["exe"])]
    if pf:
        best = max(pf, key=lambda p: max(p["last_runs"]))
        ev.append({"source": "prefetch", "last_run": iso(max(best["last_runs"])),
                   "run_count": sum(p["run_count"] for p in pf), "exe": best["exe"]})
    b = [x for x in bam if _under(x["path"], loc) and not _MAINT_EXE.match(Path(x["path"]).name)]
    if b:
        ev.append({"source": "bam", "last_run": iso(max(x["last_run"] for x in b))})
    return ev


# ------------------------------------------------------------------ files
def collect_files() -> tuple[list[dict], dict]:
    downloads = HOME / "Downloads"
    recent = {}
    for lnk in glob.glob(str(HOME / r"AppData\Roaming\Microsoft\Windows\Recent\*.lnk")):
        recent[Path(lnk).stem.lower()] = datetime.fromtimestamp(os.path.getmtime(lnk), tz=timezone.utc)
    jump = collect_jumplists()
    out = []
    for p in sorted(downloads.iterdir()) if downloads.is_dir() else []:
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        kind = ("installer" if ext in INSTALLER_EXT else "archive" if ext in ARCHIVE_EXT
                else "document" if ext in (".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".hwp", ".hwpx", ".pdf")
                else "other")
        f = {"path": mask_user_path(str(p)), "kind": kind, "size_bytes": p.stat().st_size, "usage_evidence": []}
        m = re.match(r"([A-Za-z][A-Za-z0-9_+\-]*?)[-_ ]v?(\d+(?:\.\d+)+)", p.name)
        if kind == "installer" and m:
            f.update(product=m.group(1), product_version=m.group(2), version_source="file_name")
        if p.name.lower() in recent:
            f["usage_evidence"].append({"source": "recent_items", "last_opened": iso(recent[p.name.lower()])})
        if str(p).lower() in jump:
            f["usage_evidence"].append({"source": "jumplist", "last_opened": iso(jump[str(p).lower()])})
        out.append(f)
    return out, {"recent_items": {"available": bool(recent), "entries": len(recent)},
                 "jumplist": {"available": bool(jump), "entries": len(jump),
                              "note": "AutomaticDestinations DestList; empty when recent-document tracking is off"}}


def collect_jumplists() -> dict:
    """{lower-case path: last access} over all jump lists (read-only)."""
    from .jumplist import destlist
    out: dict = {}
    for f in glob.glob(str(HOME / r"AppData\Roaming\Microsoft\Windows\Recent\AutomaticDestinations\*")):
        try:
            entries = destlist(Path(f).read_bytes())
        except Exception:  # noqa: BLE001 - any app can write these files; one bad file must not stop collection
            continue
        for e in entries:
            k = e["path"].lower()
            if e["last_access"] and (k not in out or e["last_access"] > out[k]):
                out[k] = e["last_access"]
    return out


def last_access_enabled() -> bool:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem") as k:
            v = winreg.QueryValueEx(k, "NtfsDisableLastAccessUpdate")[0]
    except OSError:
        return False
    return (v & 1) == 0  # low bit 1 = updates disabled (0x80000001 / 0x80000003)


# ------------------------------------------------------------------ build
def classify(name: str) -> dict:
    from .tools import _match, parse_price_table
    rows = [r for r in parse_price_table() if _match(name, r["program"]) or _match(r["program"], name)]
    if any(r["price_krw"] > 0 for r in rows):
        return {"classification": "commercial", "source": "price_table"}
    return {"classification": "unknown", "source": "not collected"}


def build(now: datetime | None = None) -> dict:
    now = now or datetime.now(KST)
    prefetch, pf_src = collect_prefetch()
    bam, bam_src = collect_bam()
    files, file_src = collect_files()
    from . import live_sources
    updates, winget_src = live_sources.collect_winget()
    store = live_sources.collect_store_apps()
    programs = []
    for p in collect_installed():
        ev = usage_for(p, prefetch, bam)
        size, size_source = p["size_bytes"], "installer" if p["size_bytes"] else None
        if not size and p["location"]:  # installer reported none: measure the program's own folder (an estimate)
            size, size_source = folder_size(p["location"]) or None, "folder"
        programs.append({"name": p["name"], "publisher": p["publisher"], "version": p["version"],
                         "install_date": p["install_date"] or now.date().isoformat(),
                         "install_date_source": p["install_date_source"],
                         # only "win32" can ever be unused; every other kind stays on hold
                         "kind": program_kind(p["name"], p["publisher"], p["location"]),
                         "install_scope": p["install_scope"], "location": mask_user_path(p["location"] or ""),
                         "uninstall_command": p["uninstall_command"], "usage_evidence": ev,
                         "size_bytes": size, "size_source": size_source if size else None,
                         "license": classify(p["name"]), "planted": False, "name_source": "registry"})
    from .licenses import load_user
    licenses = load_user()  # the same locked reader the license screen uses
    return {
        "schema_version": 1, "as_of": now.isoformat(timespec="seconds"),
        "description": "Live snapshot collected on this PC (read-only). Not for evaluation.",
        "masking": "User-name parts of paths are replaced with <user>",
        "sources": {"prefetch": pf_src, "bam": bam_src,
                    "userassist": {"available": False, "note": "not collected"},
                    "winget": winget_src,
                    # store apps leave no Prefetch-style run record, so they are counted but never judged
                    "store_apps": {"available": bool(store), "count": len(store),
                                   "names": sorted(a["name"] for a in store if a.get("name")),
                                   "note": "store apps have no run history here; usage is not judged"},
                    "jumplist": file_src["jumplist"],
                    "recent_items": file_src["recent_items"],
                    "last_access": {"enabled": last_access_enabled(),
                                    "note": "last-access time is not used as evidence"}},
        "scan_scope": {"default": r"C:\Users\<user>\Downloads", "whole_drive": False,
                       "excluded_always": [r"C:\Windows", r"C:\Program Files", r"C:\Program Files (x86)"]},
        "programs": programs, "files": files,
        "winget_updates": [{k: u[k] for k in ("name", "id", "installed", "available")} for u in updates],
        "user_licenses": licenses,
    }


def main() -> int:
    snap = build()
    LIVE_DIR.mkdir(parents=True, exist_ok=True)
    if not USER_LICENSES.exists():
        USER_LICENSES.write_text("[]\n", encoding="utf-8")  # user-entered expiries: [{"name","expiry"}]
    LIVE_SNAPSHOT.write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
    p = snap["programs"]
    print(f"saved {LIVE_SNAPSHOT.relative_to(ROOT)}: {len(p)} programs "
          f"({sum(1 for x in p if x['usage_evidence'])} with usage evidence, "
          f"{sum(1 for x in p if x['kind'] == 'win32_unmapped')} unmapped), {len(snap['files'])} files in Downloads; "
          f"prefetch since {snap['sources']['prefetch'].get('coverage_since')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
