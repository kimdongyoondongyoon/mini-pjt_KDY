"""Hallmark-designed web screen (web/) served by the standard library. Same LangGraph graph and
approval interrupt/resume as the CLI and the Streamlit app.

Run: python -B -m src.web   then open http://127.0.0.1:8600
Safety: listens on 127.0.0.1 only; POST needs the per-start token embedded in the page and a
matching Host header (stops other sites and DNS rebinding); bodies are capped at 16 KB."""
from __future__ import annotations

import json
import mimetypes
import os
import secrets
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import cleanup, licenses, schedule, status, tools
from .middleware import mask_deep
from .ui_text import ERROR_TEXT, cleanup_table

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
HOST, PORT = "127.0.0.1", 8600
TOKEN = secrets.token_urlsafe(24)
MAX_BODY = 16 * 1024
STATIC = {"/tokens.css", "/base.css", "/app.css", "/app.js", "/favicon.svg", "/skin.js", "/skin-refract.css"}


_UNTRACKABLE_KO = {"store app": "스토어 앱이라 실행 기록이 없어요",
                   "runtime/driver/component, not run directly": "런타임·드라이버 같은 구성 요소라 직접 실행하지 않아요",
                   "exe location unknown": "실행 파일 위치를 알 수 없어요",
                   "Prefetch unavailable, run the collector as administrator": "실행 기록을 못 읽었어요(관리자 권한으로 수집)"}


def detail_ko(st: dict) -> str:
    """The on-hold reason in plain Korean for the ledger."""
    if st.get("reason") == "observing":
        return f"관찰 기간이 짧아요. {st['decidable_from']}부터 판단할 수 있어요 (D-{st['d_day']})"
    if st.get("reason") == "no_record_source":
        return "사용 기록이 남지 않았어요" + (" (액세스 날짜 기록 꺼짐)" if "last-access off" in st.get("detail", "") else "")
    if st.get("reason") == "untrackable":
        inner = st.get("detail", "")[len("untrackable ("):-1]
        return _UNTRACKABLE_KO.get(inner, "추적할 수 없어요")
    if st.get("reason") == "protected":
        return "보안·관리 프로그램이라 정리 대상에서 빼요"
    return ""


def _live_as_of() -> str | None:
    """When this PC was last collected (None before the first collection)."""
    try:
        return json.loads(status.LIVE_SNAPSHOT_PATH.read_text(encoding="utf-8")).get("as_of")
    except (OSError, ValueError):
        return None


def summary() -> dict:
    """Everything the left panel and the ledger show, computed in code (no LLM)."""
    snap = status.load_snapshot()
    r = status.compute_all(snap)
    ledger = []
    for p in snap["programs"]:
        st = status.program_status(p, snap)
        ev = max(p.get("usage_evidence", []), key=lambda e: e.get("last_run") or "", default=None)
        ledger.append({"name": p["name"], "status": st["status"], "reason": st.get("reason"),
                       "detail": detail_ko(st), "last_use": st.get("last_use"),
                       "source": (ev or {}).get("source"), "run_count": (ev or {}).get("run_count")})
    order = {"unused": 0, "on_hold": 1, "in_use": 2}
    ledger.sort(key=lambda x: (order.get(x["status"], 3), x["name"].lower()))
    store = snap["sources"].get("store_apps") or {}
    return mask_deep({
        "as_of": snap["as_of"], "source": status.snapshot_source(), "mode": cleanup.mode(),
        "programs": r["programs"]["counts"], "files": r["files"]["counts"],
        "reclaimable_bytes": r["files"]["reclaimable_bytes"], "near_expiry": r["near_expiry"],
        "program_reclaimable_bytes": r["programs"]["reclaimable_bytes"],
        "program_size_unknown": len(r["programs"]["size_unknown"]),
        "program_size_from_folder": len(r["programs"]["size_from_folder"]),
        "unused_paid": r["unused_paid"], "store_apps": store.get("count", 0),
        "candidates": [{"id": c["id"], "kind": c["kind"], "name": c["name"],
                        "last_use": c["evidence"].get("last_use")} for c in tools.cleanup_candidates(snap)],
        "ledger": ledger,
        "prefetch_since": (snap["sources"].get("prefetch") or {}).get("coverage_since"),
        "live_as_of": _live_as_of(),
    })


_CHECK_LOCK = threading.Lock()


def run_check() -> dict | None:
    """The web check button: the same read-only check as src.daily_check, without the Windows
    notification (the result is on screen). None when a check is already running."""
    from . import daily_check
    if not _CHECK_LOCK.acquire(blocking=False):
        return None
    try:
        r = daily_check.run(notify_user=False)
    finally:
        _CHECK_LOCK.release()
    return mask_deep({k: r[k] for k in ("as_of", "counts", "file_counts", "unused", "new_unused",
                                        "near_expiry", "prefetch_available")}
                     | {"shown_source": status.snapshot_source()})


class SourceBusy(Exception):
    """A check is already collecting; the switch waits for it."""


def set_source(body: dict) -> dict:
    """Switch the data every screen and tool reads: the fixed eval snapshot or this PC.
    Switching to this PC collects first when nothing was collected yet. Only this server process
    changes (SNAPSHOT_SOURCE); the evaluation script always forces the eval snapshot."""
    src = body.get("source")
    if src not in ("eval", "live"):
        raise ValueError("source")
    collected = None
    if src == "live" and not status.LIVE_SNAPSHOT_PATH.exists():
        collected = run_check()
        if collected is None:
            raise SourceBusy
    os.environ["SNAPSHOT_SOURCE"] = src
    return {**summary(), "collected": collected is not None}


def _agent():
    from . import agent
    return agent


def query(body: dict) -> dict:
    q = str(body.get("question") or "")
    tid = str(body.get("thread_id") or uuid.uuid4().hex)
    res = _agent().run_graph(q, thread_id=tid)
    ans = res["answer"] or {}
    return {"thread_id": tid, "text": ans.get("answer", res["text"]), "sources": ans.get("sources", []),
            "interrupted": res["interrupted"], "approval": res["approval"]}


def resume(body: dict) -> dict:
    tid = str(body.get("thread_id") or "")
    ids = [str(i) for i in (body.get("ids") or [])][:50]
    state = _agent().resume_approval(tid, ids)
    if state.get("already_processed"):
        return {"thread_id": tid, "text": "이미 처리한 승인이에요. 다시 실행하지 않았어요.", "sources": [],
                "table": None, "interrupted": False, "approval": None}
    ans = state.get("answer") or {}
    return {"thread_id": tid, "text": ans.get("answer") or "선택한 내용을 처리했어요.",
            "sources": ans.get("sources", []), "table": cleanup_table(state),
            "interrupted": bool(state.get("interrupted")), "approval": state.get("approval_payload")}


class Handler(BaseHTTPRequestHandler):
    server_version = "steward"

    def log_message(self, fmt, *args):  # keep the console quiet; nothing user-specific is logged
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' https://fonts.googleapis.com; "
                                                    "font-src https://fonts.gstatic.com; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def _host_ok(self) -> bool:
        return self.headers.get("Host", "") in (f"{HOST}:{PORT}", f"localhost:{PORT}")

    def _schedule(self, fn, *args):
        try:
            return self._json(200, fn(*args))
        except schedule.ScheduleError as e:
            return self._json(400, {"error": str(e)})
        except Exception:  # noqa: BLE001 - PowerShell or Task Scheduler trouble must not kill the server
            return self._json(500, {"error": "작업 스케줄러를 다루지 못했어요."})

    def _licenses(self, change):
        """Run one license change (or none), then answer with the fresh register."""
        try:
            extra = change() or {}
            return self._json(200, {**mask_deep(licenses.register(status.load_snapshot())), **extra})
        except licenses.LicenseError as e:
            return self._json(400, {"error": str(e)})
        except Exception:  # noqa: BLE001 - a broken file must not kill the server
            return self._json(500, {"error": "라이선스 정보를 다루지 못했어요."})

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if not self._host_ok():
            return self._send(403, b"forbidden", "text/plain")
        if path == "/":
            html = (WEB / "index.html").read_text(encoding="utf-8").replace("{{TOKEN}}", TOKEN)
            return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
        if path in STATIC:
            f = WEB / path.lstrip("/")
            return self._send(200, f.read_bytes(), (mimetypes.guess_type(f.name)[0] or "text/plain") + "; charset=utf-8")
        if path == "/api/schedule":
            return self._schedule(schedule.status)
        if path == "/api/licenses":
            return self._licenses(lambda: None)
        if path == "/api/summary":
            try:
                return self._json(200, summary())
            except Exception:  # noqa: BLE001
                return self._json(500, {"error": "요약을 읽지 못했어요. 데이터 파일을 확인해 주세요."})
        return self._send(404, b"not found", "text/plain")

    def do_POST(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0 or n > MAX_BODY:
            self.close_connection = True
            return self._json(413, {"error": "요청이 너무 커요."})
        raw = self.rfile.read(n)  # read the (capped) body first so a refusal does not reset the socket
        if not self._host_ok() or not secrets.compare_digest(self.headers.get("X-Steward-Token", ""), TOKEN):
            return self._json(403, {"error": "forbidden"})
        try:
            body = json.loads(raw or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._json(400, {"error": "요청 형식이 잘못됐어요."})
        if self.path == "/api/licenses":
            return self._licenses(lambda: {"saved": licenses.upsert(body)["name"]})
        if self.path == "/api/licenses/remove":
            return self._licenses(lambda: licenses.remove(body.get("name")))
        if self.path == "/api/licenses/import":
            return self._licenses(lambda: {"import": licenses.import_csv(body.get("csv"))})
        if self.path == "/api/schedule":
            return self._schedule(schedule.register, body)
        if self.path == "/api/schedule/remove":
            return self._schedule(schedule.remove)
        if self.path == "/api/source":
            try:
                return self._json(200, set_source(body))
            except ValueError:
                return self._json(400, {"error": "데이터는 평가 스냅샷이나 내 PC 중에서 골라 주세요."})
            except SourceBusy:
                return self._json(409, {"error": "점검이 돌고 있어요. 끝나면 다시 눌러 주세요."})
            except Exception:  # noqa: BLE001 - a collector failure must not kill the server
                return self._json(500, {"error": "내 PC 데이터를 읽지 못했어요. 터미널에서 python -B -m src.collect 로 확인해 주세요."})
        if self.path == "/api/check":
            try:
                r = run_check()
            except Exception:  # noqa: BLE001 - a collector failure must not kill the server
                return self._json(500, {"error": "점검하지 못했어요. 터미널에서 python -B -m src.daily_check 로 오류를 확인해 주세요."})
            return self._json(200, r) if r else self._json(409, {"error": "이미 점검 중이에요. 끝나면 다시 눌러 주세요."})
        try:
            if self.path == "/api/query":
                return self._json(200, query(body))
            if self.path == "/api/resume":
                return self._json(200, resume(body))
        except Exception:  # noqa: BLE001 - Bedrock or network trouble must not kill the server
            return self._json(502, {"error": ERROR_TEXT})
        return self._json(404, {"error": "not found"})


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"http://{HOST}:{PORT}  (source: {status.snapshot_source()}, cleanup: {cleanup.mode()})", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
