"""Structured answer model returned for every agent turn (LCEL + Pydantic structured output)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

ESTIMATE_MARK = "추정치(근거 없음)"
HoldReason = Literal["observing", "no_record_source", "untrackable"]


class ItemStatus(BaseModel):
    name: str = Field(min_length=1, description="program name or masked file path")
    kind: Literal["program", "file"] = "program"
    status: Literal["in_use", "unused", "on_hold"]
    hold_reason: HoldReason | None = None
    detail: str = ""

    @model_validator(mode="after")
    def _hold_reason_matches(self):
        if self.status == "on_hold" and self.hold_reason is None:
            raise ValueError("on_hold items need a hold_reason")
        if self.status != "on_hold" and self.hold_reason is not None:
            raise ValueError("hold_reason is only for on_hold items")
        return self


class Source(BaseModel):
    path: str = Field(min_length=1)
    section: str = ""


class ApprovalCandidate(BaseModel):
    id: str = Field(min_length=1)
    name: str = ""
    evidence: str = ""


class AgentAnswer(BaseModel):
    answer: str = Field(min_length=1)
    items: list[ItemStatus] = Field(default_factory=list)
    sources: list[Source] = Field(default_factory=list)
    estimate: bool = False
    approval_candidates: list[ApprovalCandidate] = Field(default_factory=list)

    @model_validator(mode="after")
    def _estimate_is_labeled(self):
        if self.estimate and ESTIMATE_MARK not in self.answer:
            raise ValueError(f"estimate answers must contain '{ESTIMATE_MARK}'")
        return self


SYSTEM_PROMPT = (
    "You answer from the evaluation snapshot and tool results only. Report each mentioned item's status, "
    "cite sources, and label amounts missing from the price table as 추정치(근거 없음) with estimate=true."
)


def build_answer_chain(llm):
    """LCEL chain: prompt | llm.with_structured_output(AgentAnswer) -> AgentAnswer."""
    from langchain_core.prompts import ChatPromptTemplate

    prompt = ChatPromptTemplate.from_messages([("system", SYSTEM_PROMPT), ("human", "{context}")])
    return prompt | llm.with_structured_output(AgentAnswer)
