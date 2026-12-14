from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar
from uuid import uuid4

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import BaseModel

from .replay import ReplayContext, ReplayUnavailable, Tape, canonical
from .tracing import Event, Run, instrument_node


@dataclass(frozen=True)
class Fault:
    intervention: str
    node: str
    category: str
    explanation: str
    observed: Callable[[Event], bool]


def field_was_cleared(event: Event, field: str) -> bool:
    change = event.changes.get(field)
    return change is not None and change.before.value is not None and change.after.value is None


def wrote_flag(event: Event, field: str, expected: bool) -> bool:
    value = event.writes.get(field)
    return value is not None and value.value is expected


class CheckpointSnapshot(BaseModel):
    checkpoint_id: str
    next_node: str
    previous_node: str
    values: dict
    baseline_interventions: tuple[str, ...]


def _fingerprint(event: Event) -> tuple:
    return (
        event.node, event.status, canonical(event.model_dump(
            mode="json", include={"reads", "writes", "changes"},
        )),
        [(call.key, call.name, canonical(call.arguments), canonical(call.result)) for call in event.tools],
    )


class LocalWorkflow(ABC):
    """Shared checkpoint replay for sequential, trusted local fixtures."""

    name: ClassVar[str]
    rules: ClassVar[dict[str, Fault]]
    default_faults: ClassVar[tuple[str, ...]]

    def __init__(self, faults: tuple[str, ...], state_schema: type, nodes: tuple, replay_from: str):
        unknown = set(faults) - self.rules.keys()
        if unknown:
            raise ValueError(f"Unknown {self.name} faults: {', '.join(sorted(unknown))}")
        if len(set(faults)) != len(faults):
            raise ValueError("Faults must be distinct")
        self.faults = faults
        self._replay_from = replay_from
        node_names = [name for name, _, _ in nodes]
        self._predecessor = [START, *node_names][node_names.index(replay_from)]
        self._interventions = frozenset(fault.intervention for fault in self.rules.values())

        builder = StateGraph(state_schema, context_schema=ReplayContext)
        previous = START
        for name, function, reads in nodes:
            builder.add_node(name, instrument_node(name, function, reads=reads))
            builder.add_edge(previous, name)
            previous = name
        builder.add_edge(previous, END)
        self.graph = builder.compile(checkpointer=InMemorySaver())
        self._checkpoint = None
        self._checkpoint_id: str | None = None
        self._original: Run | None = None
        self._original_interventions: tuple[str, ...] = ()
        self._replay_start = 0

    @abstractmethod
    def record(self, input_value: int | str, interventions: tuple[str, ...] = ()) -> Run:
        """Validate the fixture input and record a fresh execution."""

    @abstractmethod
    def regression_assertions(self, input_value: int | str) -> tuple[str, ...]:
        """Return trusted Python assertions for the fixture's objective."""

    def active(self, fault: str, runtime: Runtime[ReplayContext]) -> bool:
        return fault in self.faults and self.rules[fault].intervention not in runtime.context.interventions

    def _record_state(self, initial: dict, interventions: tuple[str, ...]) -> Run:
        self._validate_interventions(interventions)
        context = ReplayContext(interventions=frozenset(interventions))
        config = {"configurable": {"thread_id": context.run.run_id}}
        state = self.graph.invoke(initial, config, context=context)
        checkpoints = {
            snapshot.next[0]: snapshot.config
            for snapshot in self.graph.get_state_history(config)
            if len(snapshot.next) == 1
        }
        for event in context.run.events:
            event.checkpoint_id = checkpoints[event.node]["configurable"]["checkpoint_id"]
        context.run.outcome = state["outcome"]
        self._checkpoint = checkpoints[self._replay_from]
        self._checkpoint_id = self._checkpoint["configurable"]["checkpoint_id"]
        self._replay_start = next(
            index for index, event in enumerate(context.run.events) if event.node == self._replay_from
        )
        self._original = context.run.model_copy(deep=True)
        self._original_interventions = interventions
        return context.run

    def export_checkpoint(self) -> CheckpointSnapshot:
        if self._checkpoint is None or self._checkpoint_id is None:
            raise ReplayUnavailable("Record a workflow before exporting a checkpoint")
        snapshot = self.graph.get_state(self._checkpoint)
        return CheckpointSnapshot(
            checkpoint_id=self._checkpoint_id, next_node=self._replay_from,
            previous_node=self._predecessor, values=snapshot.values,
            baseline_interventions=self._original_interventions,
        )

    def restore_checkpoint(self, snapshot: CheckpointSnapshot, original: Run) -> None:
        if snapshot.next_node != self._replay_from or snapshot.previous_node != self._predecessor:
            raise ReplayUnavailable("Saved checkpoint does not match the installed workflow")
        start = next(
            (index for index, event in enumerate(original.events)
             if event.checkpoint_id == snapshot.checkpoint_id and event.node == snapshot.next_node),
            None,
        )
        if start is None:
            raise ReplayUnavailable("Saved checkpoint could not be linked to the original trace")
        self._validate_interventions(snapshot.baseline_interventions)
        config = {"configurable": {"thread_id": uuid4().hex}}
        checkpoint = self.graph.update_state(config, snapshot.values, as_node=snapshot.previous_node)
        if self.graph.get_state(checkpoint).next != (snapshot.next_node,):
            raise ReplayUnavailable("Restored checkpoint has an unexpected next node")
        self._checkpoint = checkpoint
        self._checkpoint_id = snapshot.checkpoint_id
        self._replay_start = start
        self._original = original.model_copy(deep=True)
        self._original_interventions = snapshot.baseline_interventions

    def _validate_interventions(self, interventions: tuple[str, ...]) -> None:
        if set(interventions) - self._interventions or len(set(interventions)) != len(interventions):
            raise ValueError("Interventions must be distinct registered corrections")

    def replay(self, interventions: tuple[str, ...] = ()) -> Run:
        self._validate_interventions(interventions)
        original = self._original
        if original is None or self._checkpoint is None:
            raise ReplayUnavailable("Record the original workflow before replaying")
        original_suffix = original.events[self._replay_start:]
        tape = Tape(
            recorded=tuple(call for event in original_suffix for call in event.tools),
            mode="counterfactual" if interventions else "control",
        )
        run = Run(
            original_run_id=original.run_id,
            forked_from_checkpoint_id=self._checkpoint_id,
        )
        context = ReplayContext(
            run=run, tape=tape, event_offset=self._replay_start,
            interventions=frozenset((*self._original_interventions, *interventions)),
        )
        state = self.graph.invoke(None, self._checkpoint, context=context)
        run.outcome = state["outcome"]

        thread = self._checkpoint["configurable"]["thread_id"]
        latest = self.graph.get_state({"configurable": {"thread_id": thread}})
        for event in reversed(run.events):
            if latest.parent_config is None:
                raise ReplayUnavailable("Replay checkpoint lineage is incomplete")
            latest = self.graph.get_state(latest.parent_config)
            event.checkpoint_id = latest.config["configurable"]["checkpoint_id"]

        if not interventions and (
            list(map(_fingerprint, run.events)) != list(map(_fingerprint, original_suffix))
            or run.outcome != original.outcome
        ):
            raise ReplayUnavailable("Control replay diverged from the original suffix")
        return run
