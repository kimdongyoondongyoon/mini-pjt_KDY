"""Stage 3 screen tests with Streamlit AppTest. The graph calls are faked: no Bedrock."""
import json
from pathlib import Path

import pytest
from langchain_core.messages import ToolMessage
from streamlit.testing.v1 import AppTest

from src import agent, tools

APP = str(Path(__file__).resolve().parent.parent / "app.py")


def new_app():
    at = AppTest.from_file(APP, default_timeout=30)
    at.run()
    assert not at.exception, at.exception
    return at


def sidebar_text(at) -> str:
    parts = [m.value for m in at.sidebar.markdown] + [t.value for t in at.sidebar.text]
    parts += [c.value for c in at.sidebar.caption] + [str(x.value) for x in at.sidebar.metric]
    parts += [i.value for i in at.sidebar.info] + [w.value for w in at.sidebar.warning]
    return "\n".join(parts)


def test_sidebar_summary_matches_snapshot_expected(monkeypatch):
    monkeypatch.delenv("CLEANUP_MODE", raising=False)
    at = new_app()
    assert [m.value for m in at.sidebar.metric] == ["2", "13", "2"]  # unused / in use / on hold programs
    txt = sidebar_text(at)
    assert "미사용 1 / 사용 중 1 / 보류 2" in txt
    assert "26,542,080 bytes" in txt
    assert "Adobe Acrobat Pro 2026-12-10 (D-15)" in txt
    assert "미리보기" not in txt and "실제 실행" not in txt  # no mode wording while nothing would run
    for name in ("7-Zip", "반디집 (Bandizip) Professional", "node-v20.11.0-x64.msi"):
        assert name in txt
    assert "Google Chrome" not in txt  # in-use programs are never cleanup candidates


def test_live_mode_is_shown(monkeypatch):
    monkeypatch.setenv("CLEANUP_MODE", "live")
    assert "실제 실행" in sidebar_text(new_app())


def test_chat_answer_uses_graph(monkeypatch):
    seen = []
    monkeypatch.setattr(agent, "run_graph", lambda q, **kw: seen.append(q) or {
        "text": "7-Zip은 미사용이에요.\n\n출처:\n- data/snapshot/snapshot.json", "interrupted": False,
        "thread_id": "t", "approval": None})
    at = new_app()
    at.chat_input[0].set_value("안 쓰는 프로그램 알려줘").run()
    assert seen == ["안 쓰는 프로그램 알려줘"]
    assert "7-Zip은 미사용이에요" in at.chat_message[1].markdown[0].value


def test_bedrock_error_does_not_crash(monkeypatch):
    def boom(q, **kw):
        raise RuntimeError("ThrottlingException")
    monkeypatch.setattr(agent, "run_graph", boom)
    at = new_app()
    at.chat_input[0].set_value("안녕").run()
    assert not at.exception
    assert "잠시 후 다시 시도" in at.chat_message[1].markdown[0].value


def _interrupt(monkeypatch):
    cands = tools.cleanup_candidates()
    payload = {"type": "cleanup_approval", "candidate_ids": [c["id"] for c in cands], "candidates": cands}
    monkeypatch.setattr(agent, "run_graph", lambda q, **kw: {
        "text": "승인이 필요해요.", "interrupted": True, "thread_id": "th1", "approval": payload})
    return payload


def test_approval_panel_and_single_resume(monkeypatch):
    payload = _interrupt(monkeypatch)
    resumed = []
    run = {"mode": "dry_run", "results": [{"id": "file:node-v20.11.0-x64.msi", "kind": "file", "action": "recycle",
                                           "target": "C:\\Users\\<user>\\Downloads\\node-v20.11.0-x64.msi",
                                           "status": "planned"}]}
    msg = ToolMessage(content=json.dumps({"cleanup": run}, ensure_ascii=False), tool_call_id="c1",
                      name="request_cleanup_approval")

    def fake_resume(tid, ids):
        resumed.append((tid, ids))
        return {"answer": {"answer": "계획만 보여드려요.", "sources": []}, "messages": [msg]}
    monkeypatch.setattr(agent, "resume_approval", fake_resume)

    at = new_app()
    at.chat_input[0].set_value("안 쓰는 거 정리해줘").run()
    boxes = at.sidebar.checkbox
    assert len(boxes) == len(payload["candidates"])
    assert at.chat_input[0].disabled  # no new question while the approval is pending
    next(b for b in boxes if "node-v20" in b.label).check()
    at.sidebar.button[1].click().run()  # "선택 항목 승인" ([0] is "새 대화")
    assert resumed == [("th1", ["file:node-v20.11.0-x64.msi"])]
    assert not at.sidebar.checkbox  # panel gone: the approval cannot be resumed again
    last = at.chat_message[-1]
    assert "계획만" in last.markdown[0].value
    assert at.table[0].value.iloc[0]["결과"] == "처리 예정(실행 안 함)"
    assert "MB" not in last.markdown[0].value  # sanity: answer text, not the sidebar


def test_cancel_resumes_with_empty_selection(monkeypatch):
    _interrupt(monkeypatch)
    resumed = []
    monkeypatch.setattr(agent, "resume_approval", lambda tid, ids: resumed.append(ids) or {
        "answer": {"answer": "아무것도 정리하지 않았어요.", "sources": []}, "messages": []})
    at = new_app()
    at.chat_input[0].set_value("안 쓰는 거 정리해줘").run()
    at.sidebar.button[2].click().run()  # "취소"
    assert resumed == [[]]


def test_conversation_keeps_one_thread(monkeypatch):
    threads = []
    monkeypatch.setattr(agent, "run_graph", lambda q, thread_id=None: threads.append(thread_id) or {
        "text": "답", "interrupted": False, "thread_id": thread_id, "approval": None})
    at = new_app()
    at.chat_input[0].set_value("첫 질문").run()
    at.chat_input[0].set_value("후속 질문").run()
    assert threads[0] and threads[0] == threads[1]
    at.sidebar.button[0].click().run()  # "새 대화"
    at.chat_input[0].set_value("새 질문").run()
    assert threads[2] != threads[0]
    assert len(at.chat_message) == 2  # old messages cleared


def test_live_source_screen_runs(monkeypatch):
    from src import collect
    if not collect.LIVE_SNAPSHOT.exists():
        pytest.skip("run python -B -m src.collect first")
    monkeypatch.setenv("SNAPSHOT_SOURCE", "live")
    at = new_app()
    assert "실사용 수집" in sidebar_text(at)
