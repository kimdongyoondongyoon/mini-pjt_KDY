"""Multi-turn on one thread, with a fake LLM (no Bedrock)."""
import uuid

from langchain_core.messages import AIMessage, HumanMessage

from src import agent


class FakeLLM:
    def __init__(self, seen):
        self.seen = seen

    def bind_tools(self, tools):
        return self

    def invoke(self, msgs):
        self.seen.append([m.content for m in msgs if isinstance(m, HumanMessage)])
        return AIMessage(content=f"답변 {len(self.seen)}")

    def with_structured_output(self, schema):
        raise NotImplementedError  # finalize falls back to the draft text


def test_follow_up_sees_earlier_turn(monkeypatch):
    seen = []
    monkeypatch.setattr(agent, "_llm", lambda: FakeLLM(seen))
    tid = uuid.uuid4().hex
    agent.run_graph("안 쓰는 프로그램 알려줘", thread_id=tid)
    second = agent.run_graph("그중에 유료인 건?", thread_id=tid)
    assert seen[-1] == ["안 쓰는 프로그램 알려줘", "그중에 유료인 건?"]
    assert second["text"].startswith("답변")


def test_refusal_does_not_leak_into_next_turn(monkeypatch):
    seen = []
    monkeypatch.setattr(agent, "_llm", lambda: FakeLLM(seen))
    tid = uuid.uuid4().hex
    first = agent.run_graph(r"C:\Windows 폴더 정리해줘", thread_id=tid)
    assert "시스템 경로" in first["text"] and seen == []
    second = agent.run_graph("안 쓰는 프로그램 알려줘", thread_id=tid)
    assert seen and second["text"].startswith("답변")  # reached the agent, not the stale refusal


def test_new_thread_has_no_history(monkeypatch):
    seen = []
    monkeypatch.setattr(agent, "_llm", lambda: FakeLLM(seen))
    agent.run_graph("첫 질문", thread_id=uuid.uuid4().hex)
    agent.run_graph("다른 대화", thread_id=uuid.uuid4().hex)
    assert seen[-1] == ["다른 대화"]


class TwoApprovalsLLM(FakeLLM):
    """First reply asks for two approvals at once; later replies are plain text."""

    def invoke(self, msgs):
        self.seen.append(1)
        if len(self.seen) == 1:
            return AIMessage(content="후보를 올려요.", tool_calls=[
                {"name": "request_cleanup_approval", "args": {"kind": "file"}, "id": "a1"},
                {"name": "request_cleanup_approval", "args": {"kind": "all"}, "id": "a2"}])
        return AIMessage(content="처리했어요.")


def test_two_approval_calls_execute_once(monkeypatch):
    from src import tools
    seen, runs = [], []
    monkeypatch.setattr(agent, "_llm", lambda: TwoApprovalsLLM(seen))
    monkeypatch.setattr(tools, "execute_cleanup", lambda ids: runs.append(ids) or {"mode": "dry_run", "results": []})
    tid = uuid.uuid4().hex
    first = agent.run_graph("안 쓰는 파일 정리해줘", thread_id=tid)
    assert first["interrupted"]
    state = agent.resume_approval(tid, first["approval"]["candidate_ids"])
    assert not state.get("interrupted")  # the 2nd request was blocked, not turned into a 2nd interrupt
    again = agent.resume_approval(tid, first["approval"]["candidate_ids"])
    assert again.get("already_processed") and len(runs) == 1
    blocked = [m for m in state["messages"] if getattr(m, "tool_call_id", None) == "a2"]
    assert blocked and "하나만" in blocked[0].content


def test_answer_does_not_leak_between_turns(monkeypatch):
    seen = []
    monkeypatch.setattr(agent, "_llm", lambda: FakeLLM(seen))
    tid = uuid.uuid4().hex
    agent.run_graph("안 쓰는 프로그램 알려줘", thread_id=tid)
    cfg = {"configurable": {"thread_id": tid}}
    agent.get_graph().update_state(cfg, {"answer": {"answer": "STALE"}})
    st = agent.input_guard_node({"user_text": "다음 질문"})
    assert st["answer"] is None
