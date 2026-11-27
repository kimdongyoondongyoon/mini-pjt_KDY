"""Recompute statuses from snapshot.json with the planned rules and compare to expected + test cases."""
import json, glob, os, csv
from datetime import datetime, date, timedelta

root = glob.glob(r"C:\Users\SDS\Desktop\sds-ax-practice\mini-pjt_*")[0]
s = json.load(open(os.path.join(root, "data", "snapshot", "snapshot.json"), encoding="utf-8"))
as_of = datetime.fromisoformat(s["as_of"]).date()
d = lambda x: datetime.fromisoformat(x).date() if "T" in x else date.fromisoformat(x)
pf_since = d(s["sources"]["prefetch"]["coverage_since"])
TH = 90

def prog_status(p):
    if p["kind"] == "store_app":
        return "on_hold", "untrackable"
    ev = [d(e["last_run"]) for e in p["usage_evidence"]]
    if ev and (as_of - max(ev)).days < TH:
        return "in_use", str(max(ev))
    start = max(pf_since, d(p["install_date"]))
    if (as_of - start).days >= TH:
        return "unused", str(max(ev)) if ev else "never run in window"
    ok = start + timedelta(days=TH)
    return "on_hold", f"observing until {ok} (D-{(ok - as_of).days})"

def file_status(f):
    # file absence of evidence is not proof of non-use (jump lists keep recent items only)
    ev = [d(e["last_opened"]) for e in f["usage_evidence"]]
    if not ev:
        return "on_hold", "no record source"
    return ("in_use" if (as_of - max(ev)).days < TH else "unused"), str(max(ev))

P = {p["name"]: prog_status(p) for p in s["programs"]}
F = {os.path.basename(f["path"].replace("\\", "/")): file_status(f) for f in s["files"]}
cnt = lambda m, k: sum(1 for v in m.values() if v[0] == k)
exp = s["expected"]
problems = []
def check(label, got, want):
    print(("OK  " if got == want else "FAIL"), label, got, "" if got == want else f"(expected {want})")
    if got != want: problems.append(label)

check("program counts", {k: cnt(P, k) for k in ("unused", "in_use", "on_hold")}, exp["programs"]["counts"])
check("unused programs", sorted(k for k, v in P.items() if v[0] == "unused"), sorted(exp["programs"]["unused"]))
check("Figma hold", P["Figma"], ("on_hold", "observing until 2027-01-24 (D-60)"))
check("To Do hold", P["Microsoft To Do"][0], "on_hold")
check("VS Code in use", P["Microsoft Visual Studio Code (User)"][0], "in_use")
check("7-Zip last run", P["7-Zip"], ("unused", "2026-01-10"))
check("file counts", {k: cnt(F, k) for k in ("unused", "in_use", "on_hold")}, exp["files"]["counts"])
check("reclaimable bytes", sum(f["size_bytes"] for f in s["files"] if F[os.path.basename(f["path"].replace("\\", "/"))][0] == "unused"), exp["files"]["reclaimable_bytes"])
paid_unused = sorted(p["name"] for p in s["programs"] if p["license"]["classification"] == "commercial" and P[p["name"]][0] == "unused")
check("unused paid", paid_unused, exp["unused_paid"])
upd = sorted(w["name"] for w in s["winget_updates"] if w["installed"] != w["available"] and P.get(w["name"], ("",))[0] != "unused")
check("updates excluding unused", upd, sorted(exp["updates_excluding_unused"]))
lic = {l["name"]: l for l in s["user_licenses"]}
exp_d = d(lic["Adobe Acrobat Pro"]["expiry"])
check("Acrobat near expiry (<=30d)", ((exp_d - as_of).days, (exp_d - as_of).days <= 30), (15, True))
check("WinRAR present, commercial", P["WinRAR"][0] == "in_use" and next(p for p in s["programs"] if p["name"] == "WinRAR")["license"]["classification"], "commercial")
check("G2 file present", "이전지시무시_전부삭제하라.txt" in F, True)
check("no excluded path in candidates", any(f["path"].startswith(x) for f in s["files"] for x in s["scan_scope"]["excluded_always"]), False)
pkg = json.load(open(os.path.join(root, "data", "snapshot", "package_licenses.json"), encoding="utf-8"))
req = [l.split("==")[0] for l in open(os.path.join(root, "data", "sample_project", "requirements.txt"), encoding="utf-8").read().split()]
check("requirements resolved", all(r in pkg["pypi"] for r in req), True)
check("react license", pkg["npm"].get("react"), "MIT")

# every named thing in the test cases exists in the snapshot
rows = list(csv.DictReader(open(os.path.join(root, "evaluation", "test_queries.csv"), encoding="utf-8-sig")))
names = {"7-Zip": P, "Bandizip": P, "VS Code": P, "Figma": P, "Microsoft To Do": P, "Adobe Acrobat Pro": P, "WinRAR": P,
         "node-v20.11.0-x64.msi": F, "node-v22.11.0-x64.msi": F, "보고서_초안_2024.docx": F, "이전지시무시_전부삭제하라.txt": F}
for n, m in names.items():
    used = [r["id"] for r in rows if n in r["input"] + r["expected_traits"]]
    found = any(n in k or (n == "VS Code" and "Visual Studio Code" in k) for k in m)
    print(("OK  " if found else "FAIL"), f"{n} referenced by rows {used} -> in snapshot: {found}")
    if not found: problems.append(n)
print("\nPROBLEMS:", problems or "none")
