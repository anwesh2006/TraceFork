from copy import deepcopy
from dataclasses import dataclass, field
import json
from typing import Any, Callable

from .tracing import ToolCall, TraceContext


class ReplayUnavailable(Exception):
    """A controlled execution cannot continue with the available inputs."""


def canonical(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass
class Tape:
    recorded: tuple[ToolCall, ...] = ()
    mode: str = "record"
    position: int = 0

    def call(
        self, context: TraceContext, name: str, arguments: dict, simulate: Callable
    ) -> Any:
        recorded = self.recorded[self.position] if self.position < len(self.recorded) else None
        self.position += 1
        matches = (
            recorded is not None
            and recorded.name == name
            and canonical(recorded.arguments) == canonical(arguments)
        )
        if self.mode != "record" and matches:
            result = deepcopy(recorded.result)
            source = "recorded"
        elif self.mode == "control" or simulate is None:
            raise ReplayUnavailable(f"No matching recording for {name} call {self.position}")
        else:
            result = simulate(**deepcopy(arguments))
            source = "fixture" if self.mode == "record" else "simulation"

        context.pending_tools.append(ToolCall(
            name=name, arguments=deepcopy(arguments), result=deepcopy(result), source=source
        ))
        return result


@dataclass
class ReplayContext(TraceContext):
    tape: Tape = field(default_factory=Tape)
    interventions: frozenset[str] = frozenset()
