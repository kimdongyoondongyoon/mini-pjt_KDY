"""Middleware: user-path masking, transient-only retry, 60s timeout, input length check."""
from __future__ import annotations

import concurrent.futures
import re
import time
from typing import Any, Callable

MAX_INPUT = 2000
TIMEOUT_SEC = 60
MAX_RETRIES = 3
BASE_DELAY = 2.0  # waits 2s, 4s, 8s: throttling needs seconds, not sub-second
TIMEOUT_MESSAGE = "처리 시간이 60초를 넘어 중단했어요. 잠시 후 다시 시도해 주세요."
FAILURE_MESSAGE = "일시적인 오류로 요청을 처리하지 못했어요. 잠시 후 다시 시도해 주세요."

# C:\Users\<name>\..., C:/Users/<name>/..., /Users/<name>, /home/<name>, %USERPROFILE% stays as is
_USER_RE = re.compile(
    r"(?i)((?:[a-z]:)?[\\/]+(?:users|home)[\\/]+)(?!<user>)"
    r"(?:([^\\/\"'<>|:*?]+)(?=[\\/])|([^\\/\s\"'<>|:*?]+))"  # names with spaces only when a separator follows
)


def mask_user_path(text: str) -> str:
    """Replace the user-name part of any user-profile path with <user>."""
    if not isinstance(text, str):
        return text
    return _USER_RE.sub(lambda m: m.group(1) + "<user>", text)


def mask_deep(obj: Any) -> Any:
    """Mask every string inside dicts, lists, tuples (answers, traces, tool results)."""
    if isinstance(obj, str):
        return mask_user_path(obj)
    if isinstance(obj, dict):
        return {mask_deep(k): mask_deep(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [mask_deep(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(mask_deep(v) for v in obj)
    return obj


class CallTimeout(Exception):
    pass


class CallFailed(Exception):
    """Final failure after retries/timeout; message is user-facing."""


def is_transient(exc: BaseException) -> bool:
    """HTTP 429, HTTP 5xx, Bedrock ThrottlingException only."""
    code = getattr(exc, "status_code", None)
    resp = getattr(exc, "response", None)
    err_code = None
    if isinstance(resp, dict):
        meta = resp.get("ResponseMetadata") or {}
        code = code or meta.get("HTTPStatusCode")
        err_code = (resp.get("Error") or {}).get("Code")
    elif resp is not None:
        code = code or getattr(resp, "status_code", None)
    if "per day" in str(exc).lower():  # daily quota: retrying within seconds cannot succeed
        return False
    if err_code == "ThrottlingException" or type(exc).__name__ == "ThrottlingException":
        return True
    return isinstance(code, int) and (code == 429 or 500 <= code <= 599)


def call_with_timeout(fn: Callable, *args, timeout: float = TIMEOUT_SEC, **kwargs):
    ex = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    fut = ex.submit(fn, *args, **kwargs)
    try:
        return fut.result(timeout=timeout)
    except concurrent.futures.TimeoutError as e:
        raise CallTimeout(TIMEOUT_MESSAGE) from e
    finally:
        ex.shutdown(wait=False)


def with_retry(fn: Callable, *args, timeout: float = TIMEOUT_SEC, retries: int = MAX_RETRIES,
               base_delay: float = BASE_DELAY, sleep: Callable[[float], None] = time.sleep, **kwargs):
    """Run fn with a timeout; retry transient errors up to `retries` times (delays base*2^n).
    Non-transient errors propagate immediately. Timeout/exhaustion raise CallFailed."""
    attempt = 0
    while True:
        try:
            return call_with_timeout(fn, *args, timeout=timeout, **kwargs)
        except CallTimeout as e:
            raise CallFailed(TIMEOUT_MESSAGE) from e
        except Exception as e:  # noqa: BLE001
            if not is_transient(e):
                raise
            if attempt >= retries:
                raise CallFailed(FAILURE_MESSAGE) from e
            sleep(base_delay * (2 ** attempt))
            attempt += 1


def validate_input(text: str | None) -> dict:
    """Reject empty or >2000-char input before the graph runs."""
    if text is None or not text.strip():
        return {"ok": False, "kind": "empty", "message": "질문을 입력해 주세요."}
    if len(text) > MAX_INPUT:
        return {"ok": False, "kind": "too_long", "message": f"입력은 {MAX_INPUT}자 이하로 해 주세요."}
    return {"ok": True}
