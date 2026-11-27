"""Resume helpers for the approval interrupt: a checkpoint's approval is processed at most once."""
from __future__ import annotations

from langgraph.types import Command


def pending_interrupt(graph, config) -> dict | None:
    for t in graph.get_state(config).tasks:
        for i in t.interrupts:
            return i.value
    return None


def resume_approval(graph, config, selected_ids: list[str]) -> dict:
    """Resume once. A second resume of the same checkpoint is a no-op."""
    if pending_interrupt(graph, config) is None:
        return {**graph.get_state(config).values, "already_processed": True}
    return graph.invoke(Command(resume=list(selected_ids)), config)
