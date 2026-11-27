"""Approval stop and resume on the real agent graph (fake LLM, no Bedrock): unused items only, an empty or
unoffered selection runs nothing, and one approval is processed at most once."""
import uuid

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from src import agent, tools


class ApprovalLLM:
    """Asks for the approval once per turn, then only talks."""

    def __init__(self, kind="all"):
        self.kind = kind

    def bind_tools(self, tools_):
        return self

    def invoke(self, msgs):
        turn = msgs[max(i for i, m in enumerate(msgs) if isinstance(m, HumanMessage)):]
        if any(isinstance(m, ToolMessage) for m in turn):
            return AIMessage(content="확인했어요.")
        return AIMessage(content="", tool_calls=[{"name": "request_cleanup_approval", "args": {"kind": self.kind},
                                                   "id": uuid.uuid4().hex[:8], "type": "tool_call"}])

    def with_structured_output(self, schema):
        raise NotImplementedError  # finalize falls back to the draft text


@pytest.fixture(autouse=True)
def eval_data(monkeypatch):
    monkeypatch.delenv("SNAPSHOT_SOURCE", raising=False)


def start(monkeypatch, kind="all"):
    monkeypatch.setattr(agent, "_llm", lambda: ApprovalLLM(kind))
    tid = uuid.uuid4().hex
    r = agent.run_graph("안 쓰는 프로그램 지워줘", thread_id=tid)
    assert r["interrupted"]
    return tid, r["approval"]


def test_stops_at_interrupt_with_ids_and_evidence(monkeypatch):
    _, p = start(monkeypatch)
    assert p and p["type"] == "cleanup_approval"
    assert p["candidate_ids"] and len(p["candidate_ids"]) == len(p["candidates"])
    kinds = {c["kind"] for c in p["candidates"]}
    assert kinds == {"program", "file"}
    for c in p["candidates"]:
        assert c["id"] == f"{c['kind']}:{c['name']}"
        assert c["evidence"]["status"] == "unused"
        assert "usage_evidence" in c["evidence"]


def test_candidates_are_only_unused_and_not_protected():
    from src import status
    snap = status.load_snapshot()
    for c in tools.cleanup_candidates(snap):
        assert c["evidence"]["status"] == "unused"
        assert not c.get("path", "").lower().replace("\\", "/").startswith("c:/windows")


def test_kind_and_name_filters(monkeypatch):
    _, p = start(monkeypatch, kind="program")
    assert all(c["kind"] == "program" for c in p["candidates"])


def test_empty_selection_ends_without_execute(monkeypatch):
    calls = []
    monkeypatch.setattr(tools, "execute_cleanup", lambda *a, **k: calls.append(a))
    tid, _ = start(monkeypatch)
    out = agent.resume_approval(tid, [])
    assert calls == [] and out["approval"]["approved_ids"] == [] and not out.get("interrupted")
    assert out["answer"]["answer"].startswith("선택한 항목이 없어")


def test_resume_twice_processes_once(monkeypatch):
    calls = []
    monkeypatch.setattr(tools, "execute_cleanup", lambda ids: calls.append(ids) or {"mode": "dry_run", "results": []})
    tid, p = start(monkeypatch)
    pick = p["candidate_ids"][:1]
    first = agent.resume_approval(tid, pick)
    assert first["approval"]["approved_ids"] == pick and len(calls) == 1
    second = agent.resume_approval(tid, pick)
    assert second.get("already_processed") is True and len(calls) == 1


def test_unoffered_ids_are_dropped(monkeypatch):
    calls = []
    monkeypatch.setattr(tools, "execute_cleanup", lambda *a, **k: calls.append(a))
    tid, _ = start(monkeypatch)
    out = agent.resume_approval(tid, ["file:evil.exe"])
    assert out["approval"]["approved_ids"] == [] and calls == []


def test_yes_after_a_cleanup_ask_counts_as_asking():
    from langchain_core.messages import AIMessage, HumanMessage
    from src import agent
    convo = [HumanMessage(content="안 쓰는 프로그램 정리해줘"), AIMessage(content="정리 후보로 올릴까요?")]
    assert agent._cleanup_asked({"user_text": "응 올려줘", "messages": convo + [HumanMessage(content="응 올려줘")]})
    assert agent._cleanup_asked({"user_text": "네", "messages": convo + [HumanMessage(content="네")]})
    # "yes" with no cleanup ask before it, or an unrelated sentence, never opens an approval
    other = [HumanMessage(content="반디집 라이선스 얼마야?"), AIMessage(content="27,500원이에요. 더 볼까요?")]
    assert not agent._cleanup_asked({"user_text": "응", "messages": other + [HumanMessage(content="응")]})
    assert not agent._cleanup_asked({"user_text": "Figma 라이선스 만료일 알려줘",
                                     "messages": convo + [HumanMessage(content="Figma 라이선스 만료일 알려줘")]})


def test_approval_names_vague_means_all_and_used_item_is_refused_with_reason(monkeypatch):
    from src import agent, tools
    monkeypatch.delenv("SNAPSHOT_SOURCE", raising=False)
    pool = tools.cleanup_candidates(kind="program")
    assert agent._approval_names(["미사용 프로그램 2개"], pool, "program") == (None, None)  # vague: offer all
    names, why = agent._approval_names(["Bandizip"], pool, "program")
    assert names == ["반디집 (Bandizip) Professional"] and why is None
    names, why = agent._approval_names(["Google Chrome"], pool, "program")  # real program, in use
    assert names == [] and "미사용이 아니라서" in why and "7-Zip" in why


def test_model_asking_permission_after_a_cleanup_request_opens_the_card(monkeypatch):
    from langchain_core.messages import AIMessage, HumanMessage
    from src import agent
    monkeypatch.delenv("SNAPSHOT_SOURCE", raising=False)
    state = {"user_text": "안 쓰는 프로그램 정리해줘", "messages": [HumanMessage(content="안 쓰는 프로그램 정리해줘")]}
    asked = AIMessage(content="미사용은 7-Zip, 반디집 (Bandizip) Professional이에요. 두 프로그램을 정리 후보로 올릴까요?")
    call = agent._missed_approval(state, asked)
    assert call["name"] == "request_cleanup_approval" and call["args"]["kind"] == "program"
    assert set(call["args"]["names"]) == {"7-Zip", "반디집 (Bandizip) Professional"}
    # no permission question (e.g. "VS Code는 사용 중이라 지우면 안 돼요"), or no cleanup request: nothing added
    assert agent._missed_approval(state, AIMessage(content="VS Code는 사용 중이라 정리 후보가 아니에요.")) is None
    q = {"user_text": "안 쓰는 프로그램 알려줘", "messages": [HumanMessage(content="안 쓰는 프로그램 알려줘")]}
    assert agent._missed_approval(q, asked) is None
    # already asked this turn: never a second approval
    done = {**state, "messages": state["messages"] + [AIMessage(content="", tool_calls=[
        {"name": "request_cleanup_approval", "args": {}, "id": "x", "type": "tool_call"}])]}
    assert agent._missed_approval(done, asked) is None
