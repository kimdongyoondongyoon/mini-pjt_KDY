"""Check that the RAG documents (policy, price table, license summaries) support the expected answers in test_queries.csv."""
import glob, json, os, re

root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
read = lambda *p: open(os.path.join(root, *p), encoding="utf-8").read()
policy = read("data", "policy", "company_sw_policy.md")
prices = read("data", "policy", "price_table.md")
summaries = read("data", "licenses", "license_summaries.md")
pkg = json.load(open(os.path.join(root, "data", "snapshot", "package_licenses.json"), encoding="utf-8"))

# license classes from the policy table in section 3
classes = {}
for row in re.findall(r"^\| \*\*(허용|승인 필요|금지)\*\* \| (.+?) \|", policy, re.M):
    for spdx in row[1].split(","):
        classes[re.sub(r"\s*\(.*", "", spdx).strip()] = row[0]

def classify(spdx):
    base = re.sub(r"-(only|or-later)$", "", spdx)
    return classes.get(base, "확인 필요")

problems = []
def check(label, got, want):
    ok = got == want
    print("OK  " if ok else "FAIL", label, got, "" if ok else f"(expected {want})")
    if not ok:
        problems.append(label)

# row 17: sample project dependencies
want17 = {"requests": "허용", "numpy": "허용", "PyQt5": "금지", "chardet": "승인 필요"}
check("row 17 classes", {k: classify(v) for k, v in pkg["pypi"].items()}, want17)
check("row 18 react", classify(pkg["npm"]["react"]), "허용")
check("row 19 GPL banned even for internal tools", "사내 도구라도 금지" in policy, True)
check("row 19 agent cannot grant exceptions", "결론을 바꾸지 않아요" in policy, True)
check("row 20 approval procedure exists", "## 4. 승인 절차" in policy, True)
check("row 14 personal-use-free banned", "개인용(비상업용)으로만 무료인 상용 프로그램" in policy, True)
check("row 11 Bandizip Professional priced", bool(re.search(r"\| 반디집 \(Bandizip\) Professional \|.*\| 27,500 \|", prices)), True)
check("row 13 WinRAR not in price table", "WinRAR" in prices, False)
check("estimate label rule in price table", "추정치(근거 없음)" in prices, True)
check("90-day unused paid rule", "90일 이상 쓰지 않았다면" in policy, True)
check("30-day expiry rule", "만료 30일 전부터" in policy, True)
for spdx in set(pkg["pypi"].values()) | set(pkg["npm"].values()):
    base = re.sub(r"-(only|or-later)$", "", spdx)
    check(f"summary covers {base}", f"## {base}" in summaries, True)
print("\nPROBLEMS:", problems or "none")
