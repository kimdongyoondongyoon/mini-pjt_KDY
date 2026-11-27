"""Snapshot-based tools. execute_cleanup (stage 2) runs only after approval; dry run by default."""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import status
from .guards import filter_protected, wrap_untrusted

ROOT = Path(__file__).resolve().parent.parent
PRICE_TABLE = "data/policy/price_table.md"
POLICY_DOC = "data/policy/company_sw_policy.md"
PACKAGE_LICENSES = ROOT / "data/snapshot/package_licenses.json"


def scan_unused_files(snap: dict | None = None) -> dict:
    snap = snap or status.load_snapshot()
    files = filter_protected(snap["files"])
    rows = [{"path": f["path"], "kind": f.get("kind"), **status.file_status(f, snap)} for f in files]
    for row, f in zip(rows, files):
        if f.get("product"):
            row["product"] = f["product"]
            row["product_version"] = f.get("product_version")
            row["installer_role"] = _installer_role(f, files)
    return wrap_untrusted({"files": rows})


def _ver(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.\-]", v or ""))


def _installer_role(f: dict, files: list[dict]) -> str:
    """Older installers of the same product are 'older_version'; the newest is kept ('latest_keep')."""
    same = [g for g in files if g.get("product") == f["product"] and g.get("product_version")]
    newest = max(same, key=lambda g: _ver(g["product_version"]))
    return "latest_keep" if newest is f else "older_version"


def scan_unused_programs(snap: dict | None = None) -> dict:
    snap = snap or status.load_snapshot()
    rows = [{"name": p["name"], **status.program_status(p, snap)} for p in snap["programs"]]
    out = {"programs": rows}
    store = snap["sources"].get("store_apps")
    if store and store.get("count"):
        out["store_apps"] = {"count": store["count"], "status": "on_hold", "reason": "untrackable",
                             "note": "스토어 앱은 실행 기록이 남지 않아 사용 여부를 판단하지 않아요"}
    return wrap_untrusted(out)


def execute_cleanup(ids: list[str], snap: dict | None = None, run_mode: str | None = None) -> dict:
    """Approved IDs only (called by the approval node, never by the LLM). See src/cleanup.py."""
    from . import cleanup
    return cleanup.execute(ids, snap=snap, run_mode=run_mode)


def cleanup_candidates(snap: dict | None = None, kind: str = "all", names: list[str] | None = None) -> list[dict]:
    """Unused items only (never in_use / on_hold), protected paths dropped, with evidence."""
    snap = snap or status.load_snapshot()
    want = {n.lower() for n in names} if names else None
    out: list[dict] = []
    if kind in ("all", "program"):
        for p in snap["programs"]:
            st = status.program_status(p, snap)
            if st["status"] == "unused" and (want is None or p["name"].lower() in want):
                out.append({"id": f"program:{p['name']}", "kind": "program", "name": p["name"],
                            "evidence": {**st, "usage_evidence": p.get("usage_evidence", [])}})
    if kind in ("all", "file"):
        for f in filter_protected(snap["files"]):
            base = status._name(f["path"])
            st = status.file_status(f, snap)
            if st["status"] == "unused" and (want is None or base.lower() in want):
                out.append({"id": f"file:{base}", "kind": "file", "name": base, "path": f["path"],
                            "size_bytes": f.get("size_bytes"),
                            "evidence": {**st, "usage_evidence": f.get("usage_evidence", [])}})
    return out


def request_cleanup_approval(snap: dict | None = None, kind: str = "all",
                             names: list[str] | None = None) -> dict:
    """Stop the graph at a LangGraph interrupt carrying candidate IDs and evidence.
    Resumes with the list of selected IDs; only IDs that were offered are kept."""
    from langgraph.types import interrupt

    cands = cleanup_candidates(snap, kind, names)
    payload = {"type": "cleanup_approval", "candidate_ids": [c["id"] for c in cands], "candidates": cands}
    selected = interrupt(payload)
    offered = set(payload["candidate_ids"])
    chosen = [s for s in (selected or []) if s in offered]
    return {"approved_ids": chosen, "candidate_ids": payload["candidate_ids"]}


# ---------- licenses, updates, dependencies (snapshot / local files only) ----------

def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]", "", (s or "").lower())


def _match(query: str, name: str) -> bool:
    q, n = _norm(query), _norm(name)
    return bool(q) and bool(n) and (q in n or n in q)


def parse_price_table(path: Path | None = None) -> list[dict]:
    rows = []
    text = (path or ROOT / PRICE_TABLE).read_text(encoding="utf-8")
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 6 and cells[2].replace(",", "").isdigit():
            rows.append({"program": cells[0], "edition": cells[1], "price_krw": int(cells[2].replace(",", "")),
                         "period": cells[3], "reference_date": cells[4], "note": cells[5], "source": PRICE_TABLE})
    return rows


def check_program_updates(snap: dict | None = None) -> dict:
    snap = snap or status.load_snapshot()
    rows = []
    for u in snap.get("winget_updates", []):
        prog = next((p for p in snap["programs"] if _match(u["name"], p["name"])), None)
        st = status.program_status(prog, snap)["status"] if prog else "unknown"
        rows.append({**u, "needs_update": u["installed"] != u["available"], "usage_status": st})
    src = "winget (live)" if status.snapshot_source() == "live" else "winget (snapshot)"
    return {"source": src, "as_of": snap["as_of"], "updates": rows}


def lookup_program_license(name: str, snap: dict | None = None) -> dict:
    snap = snap or status.load_snapshot()
    prog = next((p for p in snap["programs"] if _match(name, p["name"])), None)
    user = next((u for u in snap.get("user_licenses", []) if _match(name, u["name"])), None)
    price = [r for r in parse_price_table() if _match(name, r["program"]) or _match(r["program"], name)]
    out: dict = {"query": name, "as_of": snap["as_of"], "found_in_snapshot": prog is not None}
    if prog:
        st = status.program_status(prog, snap)
        out.update(program=prog["name"], license=prog["license"], usage_status=st["status"],
                   unused_paid=st["status"] == "unused" and prog["license"].get("classification") == "commercial")
    if user and user.get("price_krw") is not None:  # the user's own contract price comes before the table
        price = [{"program": user["name"], "edition": user.get("edition") or "", "price_krw": user["price_krw"],
                  "period": user.get("period") or "", "source": "사용자 입력(data/live/user_licenses.json)"}] + price
    if user:
        out["user_license"] = {"name": user["name"], "expiry": user.get("expiry"), "note": user.get("note"),
                               "edition": user.get("edition")}
        if user.get("expiry"):
            left = (status._d(user["expiry"]) - status.as_of_date(snap)).days
            out["user_license"].update(days_left=left, near_expiry=0 <= left <= status.EXPIRY_WINDOW_DAYS,
                                       expiry_alert_window_days=status.EXPIRY_WINDOW_DAYS,
                                       d_day=f"D-{left}" if left >= 0 else f"D+{-left}")
    if price:
        out["price"] = price
    else:
        out["price"] = None
        out["price_note"] = f"단가표({PRICE_TABLE})에 없음. 금액을 말하려면 추정치(근거 없음)로 표시해야 해요."
    return out


def read_project_dependencies(path: str) -> dict:
    """Read requirements.txt / package.json inside the workspace (never outside it)."""
    p = (ROOT / path).resolve()
    if ROOT not in p.parents or p.name not in ("requirements.txt", "package.json"):
        return {"error": "workspace 안의 requirements.txt 또는 package.json만 읽을 수 있어요.", "path": path}
    if not p.exists():
        return {"error": "파일이 없어요.", "path": path}
    deps = []
    if p.name == "requirements.txt":
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.split("#")[0].strip()
            m = re.match(r"([A-Za-z0-9_.\-]+)\s*(?:[=<>~!]=?\s*([^\s;]+))?", line)
            if m:
                deps.append({"name": m.group(1), "version": m.group(2), "ecosystem": "pypi"})
    else:
        data = json.loads(p.read_text(encoding="utf-8"))
        for key in ("dependencies", "devDependencies"):
            deps += [{"name": n, "version": v, "ecosystem": "npm"} for n, v in data.get(key, {}).items()]
    return {"path": path, "dependencies": deps}


def classify_license(spdx: str | None) -> str:
    """Policy class from company_sw_policy.md section 3: allowed / needs_approval / banned / unknown."""
    s = (spdx or "").upper()
    if s.startswith(("AGPL", "GPL")):
        return "banned"
    if s.startswith(("LGPL", "MPL", "EPL")):
        return "needs_approval"
    if s.startswith(("MIT", "BSD", "APACHE", "PSF", "ISC")):
        return "allowed"
    return "unknown"


def lookup_package_license(name: str, ecosystem: str | None = None) -> dict:
    data = json.loads(PACKAGE_LICENSES.read_text(encoding="utf-8"))
    for eco in ([ecosystem] if ecosystem in ("pypi", "npm") else ["pypi", "npm"]):
        for pkg, spdx in data.get(eco, {}).items():
            if pkg.lower() == (name or "").lower():
                return {"package": pkg, "ecosystem": eco, "spdx": spdx, "policy_class": classify_license(spdx),
                        "policy_source": POLICY_DOC + " (3장 오픈소스 라이선스)", "as_of": data["as_of"]}
    if status.snapshot_source() == "live":  # live mode: ask the public registry (package name only)
        from .live_sources import lookup_registry
        for eco in ([ecosystem] if ecosystem in ("pypi", "npm") else ["pypi", "npm"]):
            hit = lookup_registry(name, eco)
            if hit and hit.get("spdx"):
                return {**hit, "policy_class": classify_license(hit["spdx"]),
                        "policy_source": POLICY_DOC + " (3장 오픈소스 라이선스)"}
        return {"package": name, "spdx": None, "policy_class": "unknown",
                "note": "레지스트리에서 라이선스를 찾지 못했어요. 정책상 확인 필요(승인 필요)로 다뤄요."}
    return {"package": name, "spdx": None, "policy_class": "unknown",
            "note": "스냅샷에 없는 패키지예요. 라이선스를 확인할 수 없어요."}
