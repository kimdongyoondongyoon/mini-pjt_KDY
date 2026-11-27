"""Hallmark web screen server (src/web.py): pages, summary, token/Host checks, query and resume.
The graph is faked: no Bedrock."""
import json
import socket
import threading
import urllib.error
import urllib.request

import pytest

from src import agent, web


@pytest.fixture(scope="module")
def base():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    web.PORT = port
    srv = web.ThreadingHTTPServer(("127.0.0.1", port), web.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{port}"
    srv.shutdown()


def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8")


def post(url, body, token=None, headers=None, raw=None):
    h = {"Content-Type": "application/json", **({"X-Steward-Token": token} if token else {}), **(headers or {})}
    req = urllib.request.Request(url, data=raw if raw is not None else json.dumps(body).encode(), headers=h, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_page_has_fresh_token_and_static_files(base):
    code, html = get(base + "/")
    assert code == 200 and "{{TOKEN}}" not in html and web.TOKEN in html
    for f in ("/app.css", "/app.js", "/tokens.css", "/base.css", "/favicon.svg", "/skin.js", "/skin-refract.css"):
        assert get(base + f)[0] == 200
    assert get(base + "/../src/web.py")[0] == 404  # only the listed static files are served
    assert get(base + "/web.py")[0] == 404


def test_summary_matches_snapshot(base, monkeypatch):
    monkeypatch.delenv("SNAPSHOT_SOURCE", raising=False)
    code, body = get(base + "/api/summary")
    s = json.loads(body)
    assert code == 200 and s["programs"] == {"unused": 2, "in_use": 13, "on_hold": 2}
    assert [c["id"] for c in s["candidates"]] == ["program:7-Zip", "program:반디집 (Bandizip) Professional",
                                                  "file:node-v20.11.0-x64.msi"]
    figma = next(r for r in s["ledger"] if r["name"] == "Figma")
    assert "2027-01-24" in figma["detail"] and "D-60" in figma["detail"]  # Korean detail, from code not the LLM
    assert s["ledger"][0]["status"] == "unused"  # unused first


def test_post_needs_token_and_local_host(base, monkeypatch):
    monkeypatch.setattr(agent, "run_graph", lambda q, thread_id=None: pytest.fail("must not run"))
    assert post(base + "/api/query", {"question": "x"})[0] == 403
    assert post(base + "/api/query", {"question": "x"}, token="wrong")[0] == 403
    assert post(base + "/api/query", {"question": "x"}, token=web.TOKEN, headers={"Host": "evil.example"})[0] == 403
    assert get(base + "/api/summary", headers={"Host": "evil.example:80"})[0] == 403


def test_body_limits(base):
    assert post(base + "/api/query", None, token=web.TOKEN, raw=b"x" * (web.MAX_BODY + 1))[0] == 413
    assert post(base + "/api/query", None, token=web.TOKEN, raw=b"[1, 2]")[0] == 400
    assert post(base + "/api/query", None, token=web.TOKEN, raw=b"{not json")[0] == 400


def test_query_and_resume_go_through_the_graph(base, monkeypatch):
    seen = []
    payload = {"type": "cleanup_approval", "candidate_ids": ["file:a"], "candidates": [{"id": "file:a", "name": "a", "kind": "file"}]}
    monkeypatch.setattr(agent, "run_graph", lambda q, thread_id=None: seen.append((q, thread_id)) or {
        "answer": {"answer": "승인이 필요해요.", "sources": []}, "text": "승인이 필요해요.", "interrupted": True,
        "approval": payload, "thread_id": thread_id})
    code, r = post(base + "/api/query", {"question": "안 쓰는 파일 정리해줘", "thread_id": "t1"}, token=web.TOKEN)
    assert code == 200 and r["interrupted"] and r["approval"]["candidate_ids"] == ["file:a"] and seen[0][1] == "t1"

    from langchain_core.messages import ToolMessage
    run = {"mode": "dry_run", "results": [{"id": "file:a", "target": "a", "action": "recycle", "status": "planned"}]}
    msg = ToolMessage(content=json.dumps({"cleanup": run}), tool_call_id="c", name="request_cleanup_approval")
    monkeypatch.setattr(agent, "resume_approval", lambda tid, ids: {
        "answer": {"answer": "계획만 보여드려요.", "sources": []}, "messages": [msg]})
    code, r = post(base + "/api/resume", {"thread_id": "t1", "ids": ["file:a"]}, token=web.TOKEN)
    assert code == 200 and r["table"][0]["결과"] == "처리 예정(실행 안 함)" and not r["interrupted"]

    monkeypatch.setattr(agent, "resume_approval", lambda tid, ids: {"already_processed": True})
    assert "이미 처리한" in post(base + "/api/resume", {"thread_id": "t1", "ids": []}, token=web.TOKEN)[1]["text"]


def test_graph_failure_returns_friendly_error(base, monkeypatch):
    def boom(q, thread_id=None):
        raise RuntimeError("ThrottlingException")
    monkeypatch.setattr(agent, "run_graph", boom)
    code, r = post(base + "/api/query", {"question": "안녕"}, token=web.TOKEN)
    assert code == 502 and "잠시 후" in r["error"]


def test_invented_sources_are_dropped():
    assert agent.real_source("data/policy/price_table.md") and agent.real_source("Prefetch (programs)")
    assert not agent.real_source("cleanup_tool_result") and not agent.real_source("../../Windows/win.ini")


def test_check_button_runs_the_daily_check_without_notifying(base, monkeypatch):
    from src import daily_check
    calls = []
    monkeypatch.setattr(daily_check, "run", lambda notify_user=True: calls.append(notify_user) or {
        "as_of": "2026-11-27T09:00:00+09:00", "counts": {"unused": 1, "in_use": 2, "on_hold": 3},
        "file_counts": {}, "unused": ["A"], "new_unused": ["A"], "near_expiry": {},
        "prefetch_available": True, "lines": ["x"], "notified": False})
    assert post(base + "/api/check", {})[0] == 403  # needs the page token like every POST
    code, r = post(base + "/api/check", {}, token=web.TOKEN)
    assert code == 200 and calls == [False] and r["new_unused"] == ["A"] and "lines" not in r

    assert web._CHECK_LOCK.acquire(blocking=False)  # a check is already running
    try:
        assert post(base + "/api/check", {}, token=web.TOKEN)[0] == 409
    finally:
        web._CHECK_LOCK.release()

    def boom(notify_user=True):
        raise OSError("collector failed")
    monkeypatch.setattr(daily_check, "run", boom)
    code, r = post(base + "/api/check", {}, token=web.TOKEN)
    assert code == 500 and "daily_check" in r["error"]


def test_schedule_endpoints_need_the_token_and_report_errors(base, monkeypatch):
    from src import schedule
    monkeypatch.setattr(schedule, "status", lambda: {"registered": False, "admin": True})
    seen = []
    monkeypatch.setattr(schedule, "register", lambda cfg: seen.append(cfg) or {"registered": True, **cfg})
    assert json.loads(get(base + "/api/schedule")[1]) == {"registered": False, "admin": True}
    assert post(base + "/api/schedule", {"mode": "daily", "time": "09:00"})[0] == 403
    assert post(base + "/api/schedule/remove", {})[0] == 403
    plan = {"mode": "interval", "interval": 15, "start": "2026-12-01", "time": "08:00"}
    code, r = post(base + "/api/schedule", plan, token=web.TOKEN)
    assert code == 200 and seen == [plan] and r["interval"] == 15

    def refuse():
        raise schedule.ScheduleError("자동 점검 해제는 관리자 권한이 필요해요.")
    monkeypatch.setattr(schedule, "remove", refuse)
    code, r = post(base + "/api/schedule/remove", {}, token=web.TOKEN)
    assert code == 400 and "관리자" in r["error"]


def test_source_switch_changes_what_every_screen_reads(base, monkeypatch, tmp_path):
    import os
    from src import status
    monkeypatch.delenv("SNAPSHOT_SOURCE", raising=False)
    assert post(base + "/api/source", {"source": "live"})[0] == 403  # token like every POST
    assert post(base + "/api/source", {"source": "prod"}, token=web.TOKEN)[0] == 400

    live = tmp_path / "snapshot.json"
    monkeypatch.setattr(status, "LIVE_SNAPSHOT_PATH", live)
    calls = []

    def fake_check():  # first switch to this PC collects once
        calls.append(1)
        snap = json.loads(status.SNAPSHOT_PATH.read_text(encoding="utf-8"))
        snap["as_of"] = "2026-11-27T09:00:00+09:00"
        live.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
        return {"ok": True}
    monkeypatch.setattr(web, "run_check", fake_check)
    code, r = post(base + "/api/source", {"source": "live"}, token=web.TOKEN)
    assert code == 200 and r["source"] == "live" and r["collected"] and calls == [1]
    assert os.environ["SNAPSHOT_SOURCE"] == "live" and r["as_of"].startswith("2026-11-27")
    code, r = post(base + "/api/source", {"source": "live"}, token=web.TOKEN)
    assert code == 200 and not r["collected"] and calls == [1]  # already collected: no second run

    code, r = post(base + "/api/source", {"source": "eval"}, token=web.TOKEN)
    assert code == 200 and r["source"] == "eval" and r["as_of"].startswith("2026-11-25")
    assert r["live_as_of"].startswith("2026-11-27")

    live.unlink()
    monkeypatch.setattr(web, "run_check", lambda: None)  # a check is already running
    assert post(base + "/api/source", {"source": "live"}, token=web.TOKEN)[0] == 409
    assert os.environ["SNAPSHOT_SOURCE"] == "eval"


def test_license_endpoints(base, monkeypatch, tmp_path):
    import shutil
    from src import licenses, status
    monkeypatch.delenv("SNAPSHOT_SOURCE", raising=False)
    code, body = get(base + "/api/licenses")
    reg = json.loads(body)
    assert code == 200 and reg["editable"] is False and reg["rows"]
    assert post(base + "/api/licenses", {"name": "WinRAR", "paid": True})[0] == 403  # token like every POST
    code, r = post(base + "/api/licenses", {"name": "WinRAR", "paid": True}, token=web.TOKEN)
    assert code == 400 and "평가용" in r["error"]  # evaluation data stays fixed

    live = tmp_path / "snapshot.json"
    shutil.copy(status.SNAPSHOT_PATH, live)
    monkeypatch.setattr(status, "LIVE_SNAPSHOT_PATH", live)
    monkeypatch.setattr(licenses, "USER_LICENSES", tmp_path / "u.json")
    monkeypatch.setenv("SNAPSHOT_SOURCE", "live")
    code, r = post(base + "/api/licenses", {"name": "WinRAR", "paid": True, "price_krw": "33000", "period": "연"},
                   token=web.TOKEN)
    assert code == 200 and r["saved"] == "WinRAR" and any(x["name"] == "WinRAR" for x in r["rows"])
    code, r = post(base + "/api/licenses", {"name": "WinRAR", "expiry": "2027-13-01"}, token=web.TOKEN)
    assert code == 400 and "YYYY-MM-DD" in r["error"]
    code, r = post(base + "/api/licenses/import", {"csv": "프로그램,금액\nFigma,180000\n"}, token=web.TOKEN)
    assert code == 200 and r["import"]["saved"] == ["Figma"]
    code, r = post(base + "/api/licenses/remove", {"name": "WinRAR"}, token=web.TOKEN)
    assert code == 200 and not any(x["name"] == "WinRAR" and x["user_entered"] for x in r["rows"])
