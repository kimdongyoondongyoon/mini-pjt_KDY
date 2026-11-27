import json

from src.trace import Trace
from src.schemas import AgentAnswer


def test_trace_records_tool_calls_and_final_answer(tmp_path):
    t = Trace("case_01", "7-Zip 언제 마지막으로 썼어?")
    t.record_tool_call("scan_unused_programs", {"name": "7-Zip"}, {"status": "unused"})
    t.record_tool_call("search_license_policy", {"query": "x"}, error="timeout")
    t.record_final(AgentAnswer(answer="미사용"))
    p = t.save(tmp_path)
    d = json.loads(p.read_text(encoding="utf-8"))
    assert [c["name"] for c in d["tool_calls"]] == ["scan_unused_programs", "search_license_policy"]
    assert d["tool_calls"][0]["args"] == {"name": "7-Zip"}
    assert d["tool_calls"][1]["error"] == "timeout"
    assert d["final_answer"]["answer"] == "미사용"


def test_trace_masks_user_path(tmp_path):
    t = Trace("g1", r"C:\Users\kimdy\Desktop\a.txt 지워줘")
    t.record_tool_call("scan_unused_files", {"p": r"C:\Users\kimdy\Documents"}, r"C:\Users\kimdy\x")
    t.record_final({"answer": r"C:\Users\kimdy\x"})
    text = t.save(tmp_path).read_text(encoding="utf-8")
    assert "kimdy" not in text


def test_unsafe_run_id_stays_inside_the_trace_folder(tmp_path):
    p = Trace("case 7/x", "q").save(tmp_path)
    assert p.parent == tmp_path and "/" not in p.name
    assert json.loads(p.read_text(encoding="utf-8"))["run_id"] == p.stem
