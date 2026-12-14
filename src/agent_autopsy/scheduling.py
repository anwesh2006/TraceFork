import re
from typing import TypedDict

from langgraph.runtime import Runtime

from .replay import ReplayContext
from .tracing import Run
from .workflow import Fault, LocalWorkflow, field_was_cleared, wrote_flag

FAULTS = {
    "lost_start_time": Fault(
        "restore_start_time", "handoff", "State corruption",
        "The handoff cleared the earliest meeting start.",
        lambda event: field_was_cleared(event, "earliest_start"),
    ),
    "unchecked_slot": Fault(
        "enforce_start_time", "choose_slot", "Constraint violation",
        "Slot selection skipped the earliest-start check.",
        lambda event: wrote_flag(event, "start_time_enforced", False),
    ),
}
DEMO_FAULTS = tuple(FAULTS)


class SchedulingState(TypedDict, total=False):
    requested_start: str
    earliest_start: str | None
    available_slots: list[str]
    meeting_start: str | None
    start_time_enforced: bool
    outcome: dict


def _calendar(attendee: str) -> list[str]:
    return ["14:00", "15:00", "16:00"] if attendee == "project-team" else []


class SchedulingWorkflow(LocalWorkflow):
    """Select a meeting slot from a deterministic shared-calendar fixture."""

    name = "scheduling"
    rules = FAULTS
    default_faults = DEMO_FAULTS

    def __init__(self, faults: tuple[str, ...] = DEMO_FAULTS):
        nodes = (
            ("extract", self.extract, ("requested_start",)),
            ("handoff", self.handoff, ("earliest_start",)),
            ("list_slots", self.list_slots, ()),
            ("choose_slot", self.choose_slot, ("available_slots", "earliest_start")),
            ("validate", self.validate, ("meeting_start", "available_slots", "requested_start")),
        )
        super().__init__(faults, SchedulingState, nodes, replay_from="handoff")

    @staticmethod
    def extract(state: SchedulingState, runtime: Runtime[ReplayContext]) -> dict:
        return {"earliest_start": state["requested_start"]}

    def handoff(self, state: SchedulingState, runtime: Runtime[ReplayContext]) -> dict:
        return {"earliest_start": None if self.active("lost_start_time", runtime) else state["earliest_start"]}

    @staticmethod
    def list_slots(state: SchedulingState, runtime: Runtime[ReplayContext]) -> dict:
        context = runtime.context
        slots = context.tape.call(context, "calendar", {"attendee": "project-team"}, _calendar)
        return {"available_slots": slots}

    def choose_slot(self, state: SchedulingState, runtime: Runtime[ReplayContext]) -> dict:
        earliest = state["earliest_start"]
        enforce = not self.active("unchecked_slot", runtime)
        slots = state["available_slots"]
        if enforce and earliest is not None:
            slots = [slot for slot in slots if slot >= earliest]
        return {"meeting_start": min(slots, default=None), "start_time_enforced": enforce}

    @staticmethod
    def validate(state: SchedulingState, runtime: Runtime[ReplayContext]) -> dict:
        slot = state["meeting_start"]
        violations = []
        if slot is None:
            violations.append("missing_meeting")
        elif slot not in state["available_slots"]:
            violations.append("unavailable_slot")
        elif slot < state["requested_start"]:
            violations.append("meeting_too_early")
        return {"outcome": {"passed": not violations, "violations": violations, "meeting_start": slot}}

    def record(self, start_after: str = "15:00", interventions: tuple[str, ...] = ()) -> Run:
        if not isinstance(start_after, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", start_after):
            raise ValueError("Earliest start must be a 24-hour time in HH:MM format")
        return self._record_state({"requested_start": start_after}, interventions)

    @staticmethod
    def regression_assertions(start_after: str) -> tuple[str, ...]:
        return (
            'meeting_start = corrected.outcome["meeting_start"]',
            'assert meeting_start is not None',
            f'assert meeting_start >= {start_after!r}',
        )
