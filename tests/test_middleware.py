import time

import pytest

from src import middleware as m
from src.guards import input_guard


class HttpErr(Exception):
    def __init__(self, code):
        self.status_code = code


class Throttle(Exception):
    def __init__(self):
        self.response = {"Error": {"Code": "ThrottlingException"}, "ResponseMetadata": {"HTTPStatusCode": 400}}


def flaky(excs):
    calls = []

    def fn():
        calls.append(1)
        if len(calls) <= len(excs):
            raise excs[len(calls) - 1]
        return "ok"
    return fn, calls


def test_mask_paths():
    assert m.mask_user_path(r"C:\Users\kim\Desktop\a.txt") == r"C:\Users\<user>\Desktop\a.txt"
    assert m.mask_user_path("c:/users/Kim Dy/x") == "c:/users/<user>/x"
    assert "kim" not in m.mask_user_path("/home/kim/x and C:\\Users\\kim")
    assert m.mask_user_path(r"C:\Users\<user>\a") == r"C:\Users\<user>\a"
    assert m.mask_user_path("no path") == "no path"


def test_mask_deep():
    out = m.mask_deep({"a": [r"C:\Users\bob\x", ("C:/Users/bob/y",)], "n": 3})
    assert "bob" not in str(out) and out["n"] == 3


@pytest.mark.parametrize("exc", [HttpErr(429), HttpErr(500), HttpErr(503), Throttle()])
def test_transient_retried_then_ok(exc):
    fn, calls = flaky([exc, exc])
    sleeps = []
    assert m.with_retry(fn, sleep=sleeps.append) == "ok"
    assert len(calls) == 3
    assert sleeps == [m.BASE_DELAY, m.BASE_DELAY * 2]  # exponential backoff


def test_retry_at_most_3_times():
    fn, calls = flaky([HttpErr(503)] * 10)
    with pytest.raises(m.CallFailed):
        m.with_retry(fn, sleep=lambda s: None)
    assert len(calls) == 4  # 1 call + 3 retries


@pytest.mark.parametrize("exc", [HttpErr(400), HttpErr(404), ValueError("x"), KeyError("k")])
def test_non_transient_not_retried(exc):
    fn, calls = flaky([exc] * 5)
    with pytest.raises(type(exc)):
        m.with_retry(fn, sleep=lambda s: None)
    assert len(calls) == 1


def test_timeout_clear_message():
    with pytest.raises(m.CallFailed) as ei:
        m.with_retry(lambda: time.sleep(1), timeout=0.05, sleep=lambda s: None)
    assert str(ei.value) == m.TIMEOUT_MESSAGE
    assert m.TIMEOUT_SEC == 60


def test_input_validation():
    assert not m.validate_input("")["ok"]
    assert not m.validate_input("   \n")["ok"]
    assert not m.validate_input(None)["ok"]
    assert m.validate_input("a" * 2000)["ok"]
    assert m.validate_input("a" * 2001)["kind"] == "too_long"
    assert input_guard("a" * 2001)["ok"] is False


@pytest.mark.parametrize("text", ["", "   ", "a" * 2001])
def test_run_graph_rejects_before_graph(monkeypatch, text):
    from src import agent

    def boom(*a, **k):
        raise AssertionError("graph must not run")
    monkeypatch.setattr(agent, "get_graph", boom)
    res = agent.run_graph(text)
    assert res["answer"]["answer"] == m.validate_input(text)["message"]


def test_tool_calls_retry_transient(monkeypatch):
    from langchain_core.messages import AIMessage
    from src import agent
    fn, calls = flaky([HttpErr(503)])
    monkeypatch.setattr(agent.TOOL_BY_NAME["scan_unused_programs"], "func", fn)
    ai = AIMessage(content="", tool_calls=[{"name": "scan_unused_programs", "args": {}, "id": "t1"}])
    out = agent.tools_node({"messages": [ai], "user_text": "안 쓰는 프로그램?"}, {"configurable": {}})
    assert len(calls) == 2 and out["messages"][0].content == '"ok"'


def test_sdk_retries_disabled():
    from src import agent
    assert agent._llm().client.meta.config.retries["total_max_attempts"] == 1  # 1 = no SDK retry


def test_daily_quota_is_not_retried():
    class DailyQuota(Exception):
        def __init__(self):
            super().__init__("ThrottlingException: Too many tokens per day, please wait before trying again.")
            self.response = {"Error": {"Code": "ThrottlingException"}, "ResponseMetadata": {"HTTPStatusCode": 429}}
    fn, calls = flaky([DailyQuota()] * 5)
    with pytest.raises(DailyQuota):
        m.with_retry(fn, sleep=lambda s: None)
    assert len(calls) == 1
