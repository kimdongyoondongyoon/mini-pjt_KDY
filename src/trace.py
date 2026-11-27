"""Local tracer (course pattern 11): records tool calls and the final answer per run, masked, as JSON."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from .middleware import mask_deep


def _safe_id(run_id: str) -> str:
    return re.sub(r"[^0-9A-Za-z_.-]", "_", str(run_id)) or "run"


class Trace:
    """One agent run. Everything stored is path-masked (AC8)."""

    def __init__(self, run_id: str, question: str = ""):
        self.run_id = _safe_id(run_id)
        self.question = mask_deep(question)
        self.started = time.time()
        self.tool_calls: list[dict[str, Any]] = []
        self.final_answer: Any = None

    def record_tool_call(self, name: str, args: dict | None = None, result: Any = None, error: str | None = None):
        self.tool_calls.append({
            "name": name,
            "args": mask_deep(args or {}),
            "result": mask_deep(result),
            "error": mask_deep(error),
        })

    def record_final(self, answer: Any):
        if hasattr(answer, "model_dump"):
            answer = answer.model_dump()
        self.final_answer = mask_deep(answer)

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "question": self.question,
            "tool_calls": self.tool_calls,
            "final_answer": self.final_answer,
            "duration_sec": round(time.time() - self.started, 3),
        }

    def save(self, out_dir: str | Path) -> Path:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"{self.run_id}.json"
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        return path
