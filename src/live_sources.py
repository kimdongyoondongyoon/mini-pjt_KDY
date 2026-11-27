"""Live-mode sources besides execution history: winget updates, Microsoft Store apps, and package
licenses from PyPI / npm. All read-only. Network calls send only package names to the public registries."""
from __future__ import annotations

import json
import re
import subprocess
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE_CACHE = ROOT / "data" / "live" / "package_cache.json"
TIMEOUT = 60

# ------------------------------------------------------------------ winget
_ROW = re.compile(r"^(?P<name>.+?)\s+(?P<id>\S+)\s+(?P<installed>(?:<\s)?\S+)\s+(?P<available>\S+)\s+(?P<source>winget|msstore)\s*$")


def parse_winget_upgrade(text: str) -> list[dict]:
    """Rows of `winget upgrade` (fixed-width table; long names end with '…')."""
    lines = text.replace("\r", "\n").splitlines()
    start = next((i for i, l in enumerate(lines) if re.fullmatch(r"-{20,}", l.strip())), None)
    if start is None:
        return []
    out = []
    for line in lines[start + 1:]:
        m = _ROW.match(line.strip())
        if m:
            name = re.split(r"[\x00-\x1f]", m["name"])[0].rstrip("…").strip()  # drop console-garbled tails
            out.append({"name": name, "id": m["id"].rstrip("…"),
                        "installed": m["installed"], "available": m["available"], "source": m["source"]})
    return out


def collect_winget() -> tuple[list[dict], dict]:
    try:
        r = subprocess.run(["winget", "upgrade", "--disable-interactivity"], shell=False, timeout=TIMEOUT,
                           capture_output=True, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return [], {"available": False, "note": f"winget failed: {type(e).__name__}"}
    text = r.stdout.decode("utf-8", errors="replace")
    rows = parse_winget_upgrade(text)
    if not rows and "-----" not in text:  # e.g. a source agreement is required: the user must accept it in winget
        return [], {"available": False, "note": "winget gave no table (agreements may need accepting in winget)"}
    return rows, {"available": True, "note": f"{len(rows)} upgrades listed by winget"}


# ------------------------------------------------------------------ Microsoft Store apps
_STORE_PS = ("Get-AppxPackage -PackageTypeFilter Main | Where-Object { $_.SignatureKind -eq 'Store' -and -not $_.IsFramework"
             " -and -not $_.NonRemovable }"
             " | Select-Object Name, Version, InstallLocation | ConvertTo-Json -Compress")


def collect_store_apps() -> list[dict]:
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _STORE_PS],
                           shell=False, timeout=TIMEOUT, capture_output=True, stdin=subprocess.DEVNULL)
        data = json.loads(r.stdout.decode("utf-8", errors="replace") or "[]")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return []
    data = [data] if isinstance(data, dict) else data
    out = []
    for a in data:
        loc = Path(a.get("InstallLocation") or "")
        try:
            installed = datetime.fromtimestamp(loc.stat().st_ctime, tz=timezone.utc).date().isoformat()
        except OSError:
            installed = None
        out.append({"name": a.get("Name"), "version": a.get("Version"), "install_date": installed})
    return out


# ------------------------------------------------------------------ PyPI / npm licenses
_NAME = re.compile(r"^(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*$", re.I)
_CLASSIFIER = [  # trove classifier text -> SPDX id (most specific first)
    ("GNU Affero General Public License v3", "AGPL-3.0"), ("GNU Lesser General Public License v3", "LGPL-3.0"),
    ("GNU Lesser General Public License v2", "LGPL-2.1"), ("GNU Library or Lesser General Public License", "LGPL"),
    ("GNU General Public License v3", "GPL-3.0"), ("GNU General Public License v2", "GPL-2.0"),
    ("GNU General Public License", "GPL"), ("Mozilla Public License 2.0", "MPL-2.0"),
    ("Eclipse Public License", "EPL-2.0"), ("Apache Software License", "Apache-2.0"), ("MIT License", "MIT"),
    ("BSD License", "BSD"), ("ISC License", "ISC"), ("Python Software Foundation License", "PSF-2.0"),
]


def _get_json(url: str) -> dict | None:
    req = urllib.request.Request(url, headers={"User-Agent": "license-check/1.0", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode("utf-8"))
    except (OSError, ValueError):
        return None


def spdx_from_pypi(info: dict) -> str | None:
    expr = (info.get("license_expression") or "").strip()
    if expr:
        return expr
    lic = (info.get("license") or "").strip()
    if lic and len(lic) <= 40 and "\n" not in lic:  # short license field = an id; long field = full text
        return lic
    for text, spdx in _CLASSIFIER:
        if any(text in c for c in info.get("classifiers", []) if c.startswith("License ::")):
            return spdx
    return None


def lookup_registry(name: str, ecosystem: str) -> dict | None:
    """{package, ecosystem, spdx, source} from the public registry (cached), or None."""
    if not _NAME.match(name or "") or ecosystem not in ("pypi", "npm"):
        return None
    cache = json.loads(PACKAGE_CACHE.read_text(encoding="utf-8")) if PACKAGE_CACHE.exists() else {}
    key = f"{ecosystem}:{name.lower()}"
    if key in cache:
        return cache[key]
    q = urllib.parse.quote(name, safe="@/")
    if ecosystem == "pypi":
        data = _get_json(f"https://pypi.org/pypi/{q}/json")
        spdx = spdx_from_pypi(data["info"]) if data and "info" in data else None
        source = f"https://pypi.org/project/{q}/"
    else:
        data = _get_json(f"https://registry.npmjs.org/{q}/latest")
        lic = data.get("license") if data else None
        spdx = lic.get("type") if isinstance(lic, dict) else lic
        source = f"https://www.npmjs.com/package/{q}"
    if data is None:
        return None  # network error: not cached, try again next time
    res = {"package": name, "ecosystem": ecosystem, "spdx": spdx, "source": source,
           "checked_at": datetime.now(timezone.utc).date().isoformat()}
    PACKAGE_CACHE.parent.mkdir(parents=True, exist_ok=True)
    cache[key] = res
    PACKAGE_CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    return res
