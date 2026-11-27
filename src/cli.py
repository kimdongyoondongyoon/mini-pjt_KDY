"""Simple development CLI. `--once "question"` answers one question and exits.

Last-use questions are answered straight from the snapshot (no LLM needed);
anything else is handed to the LangGraph agent in src.agent when it is available.
"""
from __future__ import annotations

import argparse
import re
import uuid
import sys

from . import status
from .guards import input_guard
from .middleware import mask_user_path

_SOURCE_LABEL = {"prefetch": "Prefetch"}
_LAST_USE_RE = re.compile(r"마지막|언제.*(썼|사용|실행)|last\s*(used|run)", re.I)


def _find_program(question: str, snap: dict) -> dict | None:
    q = question.lower()
    hits = [p for p in snap["programs"] if p["name"].lower() in q]
    return max(hits, key=lambda p: len(p["name"])) if hits else None


def answer_last_use(question: str, snap: dict | None = None) -> str | None:
    snap = snap or status.load_snapshot()
    if not _LAST_USE_RE.search(question):
        return None
    prog = _find_program(question, snap)
    if prog is None:
        return None
    st = status.program_status(prog, snap)
    ev = [e for e in prog.get("usage_evidence", []) if e.get("last_run")]
    if not ev:
        return f"{prog['name']}: 사용 기록이 없어요. 상태: {st['status']} ({st.get('reason', '')})"
    best = max(ev, key=lambda e: e["last_run"])
    day = best["last_run"][:10]
    src = _SOURCE_LABEL.get(best["source"], best["source"])
    return (f"{prog['name']}의 마지막 실행일은 {day}이에요. "
            f"근거: {src} (실행 {best.get('run_count', '?')}회, 기준일 {snap['as_of']}). "
            f"상태: {st['status']}")


def ask(question: str, thread_id: str | None = None) -> str:
    guard = input_guard(question)
    if not guard["ok"]:
        return guard["message"]
    direct = answer_last_use(question)
    if direct:
        return mask_user_path(direct)
    try:
        from .agent import run_once  # type: ignore
    except ImportError:
        return "이 질문은 에이전트(src/agent.py)가 필요해요. 아직 사용할 수 없어요."
    return mask_user_path(str(run_once(question, thread_id)))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="src.cli")
    ap.add_argument("--once", metavar="QUESTION", help="answer one question and exit")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if args.once is not None:
        print(ask(args.once))
        return 0
    print("질문을 입력하세요 (빈 줄로 종료).")
    thread = uuid.uuid4().hex  # one conversation: follow-up questions see earlier turns
    while True:
        try:
            line = input("> ")
        except EOFError:
            break
        if not line.strip():
            break
        print(ask(line, thread))
    return 0


if __name__ == "__main__":
    sys.exit(main())
