"""Stage 3 screen (layout 3-L): left sidebar = summary, cleanup candidates, approval; main = chat.
Same LangGraph graph and approval interrupt/resume as the CLI and the evaluation script.
Run: streamlit run app.py"""
from __future__ import annotations

import json
import uuid

import streamlit as st

from src import cleanup, status, tools
from src.middleware import mask_user_path

st.set_page_config(page_title="미사용 프로그램·라이선스 관리", page_icon="🧹", layout="wide",
                   initial_sidebar_state="expanded")  # 3-L: the left panel is part of the layout

from src.ui_text import ERROR_TEXT, REASON_KO, STATUS_KO, cleanup_table  # noqa: E402,F401


def agent():
    from src import agent as a  # heavy imports only when the chat is used
    return a


def init_state():
    ss = st.session_state
    ss.setdefault("messages", [])      # [{"role": "user"|"assistant", "text": str, "table": list|None}]
    ss.setdefault("conv_id", uuid.uuid4().hex)  # one LangGraph thread per conversation (follow-ups see history)
    ss.setdefault("thread_id", None)   # thread waiting at the approval interrupt
    ss.setdefault("pending", None)     # interrupt payload


def fmt_bytes(n: int) -> str:
    return f"{n / 1024 / 1024:.1f} MB ({n:,} bytes)"


# ------------------------------------------------------------------ sidebar
def sidebar():
    snap = status.load_snapshot()
    s = status.compute_all(snap)
    sb = st.sidebar
    sb.title("SW 자산 관리")
    if sb.button("새 대화", disabled=bool(st.session_state.pending)):
        st.session_state.messages, st.session_state.conv_id = [], uuid.uuid4().hex
        st.rerun()
    src = "실사용 수집" if status.snapshot_source() == "live" else "평가 스냅샷"
    sb.caption(f"기준일 {snap['as_of'][:10]} ({src})")
    mode = cleanup.mode()
    if mode == "live":
        sb.info("실제 실행이 켜져 있어요. 승인한 항목은 휴지통·공식 제거 프로그램으로 정리돼요.")
    if mode == "live" and status.snapshot_source() != "live":
        sb.warning("실제 실행은 실사용 수집 데이터(SNAPSHOT_SOURCE=live)에서만 해요. 지금은 평가 스냅샷이라 승인해도 건너뛰어요.")

    sb.subheader("요약 · 프로그램")
    p, f = s["programs"]["counts"], s["files"]["counts"]
    c1, c2, c3 = sb.columns(3)
    c1.metric("미사용", p["unused"])
    c2.metric("사용 중", p["in_use"])
    c3.metric("보류", p["on_hold"])
    sb.caption(f"파일: 미사용 {f['unused']} / 사용 중 {f['in_use']} / 보류 {f['on_hold']}")
    pb, fb = s['programs']['reclaimable_bytes'], s['files']['reclaimable_bytes']
    sb.caption(f"정리하면 확보할 공간 {fmt_bytes(pb + fb)}")
    if s['programs']['unused']:
        sb.caption(f"안 쓰는 프로그램 {len(s['programs']['unused'])}개를 지우면 {fmt_bytes(pb)}")
    if s['files']['unused']:
        sb.caption(f"안 쓰는 파일 {len(s['files']['unused'])}개를 휴지통에서 비우면 {fmt_bytes(fb)}")
    for name, when in s["near_expiry"].items():
        sb.warning(f"만료 임박: {name} {when}")
    if s["unused_paid"]:
        sb.caption("안 쓰는 유료 프로그램: " + ", ".join(s["unused_paid"]))
    with sb.expander("보류 항목과 사유"):
        for name, why in {**s["programs"]["on_hold"], **s["files"]["on_hold"]}.items():
            st.text(f"{name}: {why}")  # plain text: names are data, never markup/instructions

    sb.subheader("정리 후보 (미사용만)")
    for c in tools.cleanup_candidates(snap):
        ev = c["evidence"]
        sb.text(f"• {c['name']}\n  마지막 사용 {ev.get('last_use') or '기록 없음'}")

    if st.session_state.pending:
        approval_panel(sb, st.session_state.pending)


def approval_panel(sb, payload: dict):
    sb.subheader("승인 요청")
    sb.caption("고른 항목만 정리해요. 파일은 휴지통으로, 프로그램은 공식 제거 프로그램으로만 처리해요.")
    with sb.form("approval"):
        picked = []
        for c in payload.get("candidates", []):
            ev = c.get("evidence", {})
            label = f"{c['name']} — 마지막 사용 {ev.get('last_use') or '기록 없음'}"
            if st.checkbox(mask_user_path(label), key=f"pick_{c['id']}"):
                picked.append(c["id"])
        ok = st.form_submit_button("선택 항목 승인", type="primary")
        cancel = st.form_submit_button("취소 (아무것도 정리 안 함)")
    if ok or cancel:
        resume(picked if ok else [])
        st.rerun()


# ------------------------------------------------------------------ chat
def ask(question: str):
    ss = st.session_state
    ss.messages.append({"role": "user", "text": question})
    try:
        res = agent().run_graph(question, thread_id=ss.conv_id)
    except Exception:  # noqa: BLE001 - the screen must not crash on Bedrock or network errors
        ss.messages.append({"role": "assistant", "text": ERROR_TEXT})
        return
    ss.messages.append({"role": "assistant", "text": res["text"]})
    if res["interrupted"]:
        ss.thread_id, ss.pending = res["thread_id"], res["approval"]


def resume(selected: list[str]):
    ss = st.session_state
    tid = ss.thread_id
    ss.thread_id, ss.pending = None, None  # the panel disappears at once: one resume per approval
    if not tid:
        return
    ss.messages.append({"role": "user", "text": f"선택: {len(selected)}개 승인" if selected else "취소"})
    try:
        state = agent().resume_approval(tid, selected)
    except Exception:  # noqa: BLE001
        ss.messages.append({"role": "assistant", "text": ERROR_TEXT})
        return
    if state.get("already_processed"):
        ss.messages.append({"role": "assistant", "text": "이미 처리한 승인이에요. 다시 실행하지 않았어요."})
        return
    ans = state.get("answer")
    text = agent().render_answer(ans) if ans else "선택한 내용을 처리했어요."
    ss.messages.append({"role": "assistant", "text": text, "table": cleanup_table(state)})
    if state.get("interrupted"):  # the agent asked for another approval in the same turn
        ss.thread_id, ss.pending = tid, state["approval_payload"]


def chat():
    st.title("무엇을 확인할까요?")
    st.caption("예: 안 쓰는 프로그램 알려줘 · 반디집 라이선스 비용은? · requirements.txt 라이선스 괜찮아? · 안 쓰는 거 정리해줘")
    for m in st.session_state.messages:
        with st.chat_message(m["role"]):
            st.markdown(m["text"])
            if m.get("table"):
                st.table(m["table"])
    if st.session_state.pending:
        st.info("왼쪽 패널에서 정리할 항목을 고르고 승인하거나 취소해 주세요.")
    q = st.chat_input("질문을 입력하세요 (2,000자 이하)", disabled=bool(st.session_state.pending))
    if q:
        with st.chat_message("user"):
            st.markdown(q)  # show the question while the answer is being made
        with st.spinner("확인하고 있어요..."):
            ask(q)
        st.rerun()


init_state()
sidebar()
chat()
