from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from time import perf_counter
from typing import Any
from uuid import uuid4

from langgraph.runtime import Runtime
from pydantic import BaseModel, Field


class Value(BaseModel):
    present: bool
    value: Any = None

    @classmethod
    def read(cls, state: dict, key: str) -> "Value":
        return cls(present=key in state, value=deepcopy(state.get(key)))


class Change(BaseModel):
    before: Value
    after: Value


class ToolCall(BaseModel):
    name: str
    arguments: dict[str, Any]
    result: Any
    source: str


class Event(BaseModel):
    id: str
    node: str
    timestamp: datetime
    duration_ms: float
    status: str
    reads: dict[str, Value]
    writes: dict[str, Value]
    changes: dict[str, Change]
    tools: list[ToolCall]
    checkpoint_id: str | None = None
    error_type: str | None = None


class Run(BaseModel):
    run_id: str = Field(default_factory=lambda: uuid4().hex)
    original_run_id: str | None = None
    forked_from_checkpoint_id: str | None = None
    events: list[Event] = Field(default_factory=list)
    outcome: dict[str, Any] = Field(default_factory=dict)


@dataclass
class TraceContext:
    run: Run = field(default_factory=Run)
    pending_tools: list[ToolCall] = field(default_factory=list)
    event_offset: int = 0


def instrument_node(
    node: str, function: Callable, *, reads: tuple[str, ...]
) -> Callable:
    """Wrap a synchronous mapping-state node. It returns a plain state update."""
    def wrapped(state: dict, runtime: Runtime) -> dict:
        context: TraceContext = runtime.context
        context.pending_tools.clear()
        inputs = {key: Value.read(state, key) for key in reads}
        before = deepcopy(state)
        started = perf_counter()
        timestamp = datetime.now(timezone.utc)
        updates = {}
        error_type = None
        try:
            updates = function(state, runtime)
            return updates
        except Exception as error:
            error_type = type(error).__name__
            raise
        finally:
            writes = {key: Value.read(updates, key) for key in updates}
            changes = {}
            for key, after in writes.items():
                previous = Value.read(before, key)
                if previous != after:
                    changes[key] = Change(before=previous, after=after)
            context.run.events.append(Event(
                id=f"step-{context.event_offset + len(context.run.events) + 1:02d}",
                node=node,
                timestamp=timestamp,
                duration_ms=round((perf_counter() - started) * 1000, 3),
                status="error" if error_type else "success",
                reads=inputs,
                writes=writes,
                changes=changes,
                tools=context.pending_tools.copy(),
                error_type=error_type,
            ))

    return wrapped
