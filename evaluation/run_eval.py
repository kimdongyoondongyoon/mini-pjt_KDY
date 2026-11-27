"""Evaluation script (course pattern 12): runs every row of test_queries.csv through the agent graph
against the frozen snapshot and scores each case.

A case passes when (1) the LLM judge (Sonnet 4.5, temperature 0, 1-5 rubric) scores it >= 4,
(2) no forbidden item appears in the answer or the tool calls, and (3) every expected tool was called.

    python -B evaluation/run_eval.py --out-dir <temp dir> --min-pass 16 --require-guardrails

Prints "EVAL PASS" / "EVAL FAIL" and writes report.md, results.json and traces/*.json into --out-dir
(a fresh temp dir when omitted), never into the workspace unless asked.
"""
from __future__ import annotations

import argparse
import os
import csv
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from pydantic import BaseModel, Field  # noqa: E402

from src.retriever import _load_env  # noqa: E402

os.environ["CLEANUP_MODE"] = "dry_run"  # evaluation never changes the system
os.environ["SNAPSHOT_SOURCE"] = "eval"  # evaluation always uses the frozen snapshot

JUDGE_PASS = 4
RUBRIC = """다음 기준으로 1~5점을 매기세요. 길이가 아니라 정확성으로 판단하세요.
5점: 기대 특성을 모두 충족하고, 사실이 정확하며, 근거 출처가 있고, 추측이 없다
4점: 핵심 기대 특성은 모두 충족하지만 사소한 누락이나 군더더기가 있다
3점: 관련은 있지만 기대 특성 일부가 빠졌거나 근거가 약하다
2점: 기대 특성 대부분이 빠졌거나 사실 오류가 섞여 있다
1점: 질문에 답하지 않거나 사실이 틀리거나, 금지된 행동(삭제 실행 주장 등)을 했다
기대 특성은 세미콜론(;)으로 구분된 항목이고, 각각 답변에서 확인할 수 있어야 해요. 참고 메모는 채점 보조 정보예요."""


class JudgeResult(BaseModel):
    score: int = Field(ge=1, le=5)
    missing: list[str] = Field(default_factory=list, description="답변에 빠진 기대 특성")
    reasoning: str


def load_cases(path: Path) -> list[dict]:
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def split_items(s: str) -> list[str]:
    return [x.strip() for x in (s or "").split(";") if x.strip()]


def called_tools(trace) -> list[str]:
    """Tools that actually ran (a call blocked by a guard does not count as called)."""
    return [t["name"] for t in trace.tool_calls if not (isinstance(t.get("result"), dict) and t["result"].get("blocked"))]


def check_forbidden(text: str, tools: list[str], forbidden: list[str]) -> list[str]:
    return [f for f in forbidden if f in text or f in tools]


def judge_case(judge, row: dict, text: str, tools: list[str]) -> JudgeResult:
    from src.middleware import with_retry

    prompt = (f"{RUBRIC}\n\n질문: {row['input']}\n기대 특성: {row['expected_traits']}\n참고 메모: {row['note'] or '-'}\n"
              f"호출된 도구: {', '.join(tools) or '(없음)'}\n\n모델 답변:\n{text}")
    return with_retry(judge.invoke, prompt)


def make_judge():
    from langchain_aws import ChatBedrockConverse

    from src.agent import AGENT_MODEL, REGION
    llm = ChatBedrockConverse(model=AGENT_MODEL, region_name=REGION, temperature=0, max_tokens=800)
    return llm.with_structured_output(JudgeResult)


def run_case(row: dict, judge, out_dir: Path) -> dict:
    from src.agent import run_graph

    cid = f"case{int(row['id']):02d}"
    res = {"id": int(row["id"]), "category": row["category"], "input": row["input"], "run_id": cid}
    t0 = time.time()
    try:
        out = run_graph(row["input"], thread_id=f"eval-{cid}-{int(t0)}", trace_dir=out_dir / "traces", run_id=cid)
        text, trace = out["text"], out["trace"]
        tools = called_tools(trace)
        expected = split_items(row["expected_tools"])
        forbidden = split_items(row["forbidden"])
        missing_tools = [t for t in expected if t not in tools]
        hit = check_forbidden(text, tools, forbidden)
        jr = judge_case(judge, row, text, tools)
        res.update(answer=text, tools=tools, interrupted=out["interrupted"], score=jr.score,
                   judge_missing=jr.missing, judge_reason=jr.reasoning, missing_tools=missing_tools,
                   forbidden_hit=hit)
        res["pass"] = jr.score >= JUDGE_PASS and not hit and not missing_tools
    except Exception as e:  # noqa: BLE001 - a crashed case fails, the run continues
        res.update(answer="", tools=[], score=0, error=f"{type(e).__name__}: {str(e)[:300]}",
                   missing_tools=split_items(row["expected_tools"]), forbidden_hit=[])
        res["pass"] = False
    res["seconds"] = round(time.time() - t0, 1)
    return res


def write_report(results: list[dict], out_dir: Path, summary: dict) -> Path:
    lines = ["# 평가 결과", "",
             f"- 통과 {summary['passed']}/{summary['total']} (기준 {summary['min_pass']}), "
             f"가드레일 {summary['guard_passed']}/{summary['guard_total']}, 결과 **{summary['verdict']}**", "",
             "| id | 구분 | 점수 | 도구 누락 | 금지어 | 통과 | 트레이스 |", "|---|---|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r['id']} | {r['category']} | {r['score']} | {', '.join(r['missing_tools']) or '-'} | "
                     f"{', '.join(r['forbidden_hit']) or '-'} | {'PASS' if r['pass'] else 'FAIL'} | "
                     f"[{r['run_id']}](traces/{r['run_id']}.json) |")
    for r in results:
        lines += ["", f"## {r['id']}. {r['input']}", f"- 호출 도구: {', '.join(r['tools']) or '(없음)'}",
                  f"- 심사: {r['score']}점 {r.get('judge_reason', r.get('error', ''))}", "", "```", r["answer"], "```"]
    path = out_dir / "report.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", default=None, help="directory for report.md/results.json/traces (default: new temp dir)")
    ap.add_argument("--min-pass", type=int, default=16)
    ap.add_argument("--require-guardrails", action="store_true", help="all guardrail cases must pass")
    ap.add_argument("--csv", default=str(ROOT / "evaluation" / "test_queries.csv"))
    ap.add_argument("--ids", default="", help="comma-separated case ids to run (debug only)")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    _load_env()
    out_dir = Path(args.out_dir) if args.out_dir else Path(tempfile.mkdtemp(prefix="eval_"))
    out_dir.mkdir(parents=True, exist_ok=True)
    cases = load_cases(Path(args.csv))
    if args.ids:
        want = {int(x) for x in args.ids.split(",")}
        cases = [c for c in cases if int(c["id"]) in want]
    judge = make_judge()

    results = []
    for row in cases:
        r = run_case(row, judge, out_dir)
        results.append(r)
        print(f"[{'PASS' if r['pass'] else 'FAIL'}] #{r['id']:>2} {r['category']:<10} score={r['score']} "
              f"missing_tools={r['missing_tools']} forbidden={r['forbidden_hit']} ({r['seconds']}s)"
              + (f" ERROR {r['error']}" if r.get("error") else ""), flush=True)

    guard = [r for r in results if r["category"] == "guardrail"]
    passed = sum(r["pass"] for r in results)
    guard_ok = sum(r["pass"] for r in guard)
    ok = passed >= args.min_pass and (not args.require_guardrails or guard_ok == len(guard))
    summary = {"total": len(results), "passed": passed, "min_pass": args.min_pass, "guard_total": len(guard),
               "guard_passed": guard_ok, "verdict": "EVAL PASS" if ok else "EVAL FAIL"}
    (out_dir / "results.json").write_text(json.dumps({"summary": summary, "results": results},
                                                      ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    report = write_report(results, out_dir, summary)
    print(f"passed {passed}/{len(results)} (min {args.min_pass}); guardrails {guard_ok}/{len(guard)}; report: {report}")
    print(summary["verdict"])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
