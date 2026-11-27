"""Shared screen text: Korean labels for statuses/reasons and the per-item cleanup result table.
Used by the Streamlit app (app.py) and the web screen (src/web.py)."""
from __future__ import annotations

import json

ERROR_TEXT = "지금은 답을 만들지 못했어요. 잠시 후 다시 시도해 주세요."
STATUS_KO = {"unused": "미사용", "in_use": "사용 중", "on_hold": "보류", "planned": "처리 예정(실행 안 함)",
             "recycled": "휴지통으로 이동", "uninstalled": "제거됨", "not_found": "찾을 수 없음",
             "skipped": "건너뜀", "timeout": "시간 초과", "failed": "실패",
             "uninstaller_finished": "제거 프로그램 종료(제거 확인 안 됨)"}
REASON_KO = {"not found": "내 PC에서 파일을 찾을 수 없어요",
             "no registered uninstaller on this PC": "내 PC에 등록된 제거 프로그램이 없어요",
             "no longer an unused candidate": "지금은 미사용 후보가 아니에요",
             "protected path": "시스템 경로라 정리할 수 없어요",
             "protected program": "보안·관리 프로그램이나 런타임이라 제거하지 않아요",
             "resolves to a protected path": "실제 경로가 시스템 경로예요",
             "resolves outside the user folder": "실제 경로가 사용자 폴더 밖이에요",
             "not a regular file": "일반 파일이 아니에요",
             "live cleanup needs live data": "실제 실행은 실사용 수집 데이터로만 해요",
             "changed after the check": "점검 뒤에 바뀐 파일이에요",
             "used after the check": "점검 뒤에 실행한 기록이 있어요",
             "cannot re-check recent use": "최근 사용 여부를 다시 확인할 수 없어요(관리자 권한 필요)",
             "registry entry still present": "등록 정보가 아직 남아 있어요",
             "no Recycle Bin on this drive": "이 드라이브에는 휴지통이 없어요",
             "Recycle Bin is turned off for this drive": "이 드라이브는 휴지통이 꺼져 있어요",
             "file is larger than the Recycle Bin": "휴지통보다 큰 파일이에요",
             "evaluation data": "평가용 예시 항목이라 내 PC의 실제 프로그램·파일과 연결하지 않아요"}


def cleanup_table(state: dict) -> list[dict] | None:
    """Per-item cleanup results from the approval tool message (deterministic, not LLM text)."""
    for m in reversed(state.get("messages", [])):
        if getattr(m, "name", None) == "request_cleanup_approval":
            try:
                run = json.loads(m.content).get("cleanup")
            except (ValueError, AttributeError):
                return None
            if not run:
                return None
            return [{"항목": r.get("target") or str(r.get("id", "")).split(":", 1)[-1],
                     "작업": "휴지통으로 이동(되돌리기 가능)" if r.get("action") == "recycle" else "공식 제거 프로그램 실행",
                     "결과": STATUS_KO.get(r.get("status"), r.get("status")),
                     "이유": REASON_KO.get(r.get("reason", ""), r.get("reason", ""))}
                    for r in run["results"]]
    return None


# what each result means, said plainly; no cause is ever guessed beyond the recorded status/reason
_DONE = {"recycled": "휴지통으로 옮겼어요. 휴지통에서 되돌릴 수 있어요.",
         "uninstalled": "제거했어요. 설치 목록에서도 사라진 것을 확인했어요.",
         "uninstaller_finished": "제거 프로그램은 끝났지만 아직 설치 목록에 남아 있어요. 설정의 앱 목록에서 확인해 주세요.",
         "not_found": "내 PC에서 찾지 못해 아무것도 하지 않았어요.",
         "timeout": "제거 프로그램이 60초 안에 끝나지 않아 멈췄어요. 설정의 앱 목록에서 확인해 주세요.",
         "failed": "처리하지 못했어요."}


def cleanup_summary(run: dict | None) -> str:
    """The answer after an approval, written from the cleanup results by code (not by the LLM)."""
    results = (run or {}).get("results") or []
    if not results:
        return "선택한 항목이 없어 아무것도 정리하지 않았어요."
    dry = run.get("mode") != "live"
    evaluation = any(r.get("reason") == "evaluation data" for r in results)
    if evaluation:
        head = ("지금 화면은 평가용 예시 데이터라, 승인한 항목을 내 PC의 실제 프로그램·파일과 연결하지 않고 "
                "계획만 보여드려요. 실제로 바뀐 것은 없어요. 내 PC를 정리하려면 맨 위에서 '내 PC'로 바꿔 주세요.")
    elif dry:
        head = "실제로 바뀐 것은 없어요. 승인하신 항목은 이렇게 처리할 예정이에요."
    else:
        head = f"승인하신 {len(results)}개를 처리했어요."
    lines = [head, ""]
    for r in results:
        name = r.get("target") or str(r.get("id", "")).split(":", 1)[-1]
        how = "휴지통으로 이동" if r.get("action") == "recycle" else "공식 제거 프로그램으로 제거"
        st = r.get("status")
        if st == "planned":
            text = f"{how} 예정" + ("" if evaluation else ", 지금은 실행하지 않았어요")
        elif st == "skipped":
            text = "건너뛰었어요. " + REASON_KO.get(r.get("reason", ""), r.get("reason", ""))
        elif st == "not_found" and r.get("reason"):
            text = _DONE["not_found"] + " " + REASON_KO.get(r["reason"], r["reason"])
        else:
            text = _DONE.get(st, STATUS_KO.get(st, str(st)))
        lines.append(f"- **{name}**: {text}")
    return "\n".join(lines)

