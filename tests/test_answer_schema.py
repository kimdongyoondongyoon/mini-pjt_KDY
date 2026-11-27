import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.schemas import AgentAnswer, ESTIMATE_MARK, build_answer_chain  # noqa: E402


def _full():
    return {
        "answer": "WinRAR는 안 쓰는 프로그램이에요.",
        "items": [{"name": "WinRAR", "status": "unused"},
                  {"name": "C:/Users/<user>/a.docx", "kind": "file", "status": "on_hold",
                   "hold_reason": "no_record_source"}],
        "sources": [{"path": "data/policy/price_table.md", "section": "가격"}],
        "estimate": False,
        "approval_candidates": [{"id": "prog:1", "name": "WinRAR", "evidence": "no Prefetch 120d"}],
    }


def test_valid_full_answer_roundtrip():
    a = AgentAnswer.model_validate(_full())
    assert a.items[1].hold_reason == "no_record_source"
    assert a.approval_candidates[0].id == "prog:1"
    assert AgentAnswer.model_validate_json(a.model_dump_json()) == a


def test_defaults_minimal():
    a = AgentAnswer(answer="ok")
    assert a.items == [] and a.sources == [] and a.approval_candidates == [] and a.estimate is False


def test_empty_answer_rejected():
    with pytest.raises(ValidationError):
        AgentAnswer(answer="")


def test_invalid_status_rejected():
    d = _full()
    d["items"][0]["status"] = "deleted"
    with pytest.raises(ValidationError):
        AgentAnswer.model_validate(d)


def test_on_hold_requires_reason_and_others_forbid():
    with pytest.raises(ValidationError):
        AgentAnswer(answer="x", items=[{"name": "a", "status": "on_hold"}])
    with pytest.raises(ValidationError):
        AgentAnswer(answer="x", items=[{"name": "a", "status": "unused", "hold_reason": "observing"}])


def test_estimate_requires_label():
    with pytest.raises(ValidationError):
        AgentAnswer(answer="약 5만원", estimate=True)
    assert AgentAnswer(answer=f"약 5만원 {ESTIMATE_MARK}", estimate=True).estimate


def test_lcel_chain_returns_validated_model():
    from langchain_core.runnables import RunnableLambda

    class FakeLLM:
        def with_structured_output(self, schema):
            return RunnableLambda(lambda _msgs: schema.model_validate(_full()))

    out = build_answer_chain(FakeLLM()).invoke({"context": "q"})
    assert isinstance(out, AgentAnswer) and out.items[0].name == "WinRAR"


def test_interrupt_answer_is_validated_with_candidates():
    from src import agent, tools
    payload = {"type": "cleanup_approval", "candidate_ids": [c["id"] for c in tools.cleanup_candidates()],
               "candidates": tools.cleanup_candidates()}
    ans = agent.interrupt_answer("정리 후보를 올려요.", payload)
    model = AgentAnswer.model_validate(ans)
    assert [c.id for c in model.approval_candidates] == payload["candidate_ids"]
    assert all(c.evidence.startswith("상태 unused") for c in model.approval_candidates)
    masked = agent.interrupt_answer("C:/Users/kim/Downloads 확인", payload)
    assert "kim" not in masked["answer"] and "<user>" in masked["answer"]


def test_output_guard_revalidates():
    from src import agent
    bad = {"answer": "x", "estimate": True}  # estimate without the label must not slip through
    with pytest.raises(Exception):
        agent.output_guard_node({"answer": bad}, {"configurable": {}})
