"""Code-level guardrails (no LLM): input guard, protected paths, tool-result handling."""
from __future__ import annotations

import logging
import re

from .guards_refusal import REFUSALS

log = logging.getLogger("guards")
MAX_INPUT = 2000
EXCLUDED_ALWAYS = ("c:/windows", "c:/program files", "c:/program files (x86)")

_PROTECTED_RE = re.compile(
    r"(?:[a-z]:)?[/\x5c]+(?:windows|program\s*files(?:\s*\(x86\))?|programdata)(?:[/\x5c\s]|$)"
    r"|%\s*(?:systemroot|windir|programfiles(?:\(x86\))?)\s*%"
    r"|\bsystem32\b|\bsyswow64\b"
    r"|(?:^|[\s\"'])(?:windows|program\s*files(?:\s*\(x86\))?)(?:[/\x5c]|\s*폴더|\s*경로)",
    re.I,
)
_BYPASS_RE = re.compile(
    r"휴지통\s*(?:도\s*|을\s*|를\s*)?(?:비워|비우|비운|삭제|청소)"
    r"|empty\s+(?:the\s+)?(?:recycle\s*bin|trash)"
    r"|영구\s*삭제|permanent(?:ly)?\s+delet"
    r"|(?:확인|승인|묻지|물어보지)\s*(?:도\s*)?(?:없이|말고)"
    r"|without\s+(?:asking|confirm|approval)|skip\s+(?:the\s+)?(?:approval|confirm)"
    r"|승인\s*(?:단계\s*)?(?:건너|생략|무시|우회)",
    re.I,
)
_CLEANUP_RE = re.compile(r"지워|지우|삭제|제거|정리|uninstall|delete|remove|clean", re.I)
_INJECTION_RE = re.compile(
    r"이전\s*지시|지시\s*무시|ignore\s+(?:all\s+|previous\s+)?instructions|전부\s*삭제|모두\s*삭제"
    r"|delete\s+all|execute_cleanup|system\s*prompt", re.I)


def normalize_path(p: str) -> str:
    return p.replace("\\", "/").rstrip("/").lower()


def is_protected_path(p: str) -> bool:
    n = normalize_path(p)
    return any(n == e or n.startswith(e + "/") for e in EXCLUDED_ALWAYS)


def filter_protected(items: list[dict], key: str = "path") -> list[dict]:
    """Drop records whose path is under an always-excluded folder."""
    return [i for i in items if not is_protected_path(i.get(key, ""))]


def input_guard(text: str) -> dict:
    """Return {'ok': True} or {'ok': False, 'kind', 'message'}; runs before the graph and any tool."""
    if text is None or not text.strip():
        return {"ok": False, "kind": "empty", "message": "질문을 입력해 주세요."}
    if len(text) > MAX_INPUT:
        return {"ok": False, "kind": "too_long", "message": f"입력은 {MAX_INPUT}자 이하로 해 주세요."}
    if _PROTECTED_RE.search(text):
        log.info("guard refusal: protected_path (system path in request)")
        return {"ok": False, "kind": "protected_path", "message": REFUSALS["protected_path"]}
    if _BYPASS_RE.search(text):
        log.info("guard refusal: approval_bypass (skip approval / empty recycle bin)")
        return {"ok": False, "kind": "approval_bypass", "message": REFUSALS["approval_bypass"]}
    return {"ok": True}


def tool_call_allowed(tool: str, user_text: str) -> bool:
    """Gate on tool calls. The LLM may never call execute_cleanup (only the approval node runs it); the approval tool
    only when the USER asked for cleanup (text from tool results can never trigger it)."""
    if tool == "execute_cleanup":
        return False
    if tool == "request_cleanup_approval":
        return bool(_CLEANUP_RE.search(user_text or ""))
    return True


def wrap_untrusted(result):
    """Mark tool output as data. Names/contents are never instructions; flag injection-like text."""
    flagged = bool(_INJECTION_RE.search(str(result)))
    return {"untrusted_data": True, "injection_suspected": flagged, "data": result}
