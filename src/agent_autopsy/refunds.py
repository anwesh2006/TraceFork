from pathlib import Path
from typing import TypedDict

from langgraph.runtime import Runtime

from .registry import WorkflowSpec
from .replay import ReplayContext
from .tracing import Run
from .workflow import Fault, LocalWorkflow, field_was_cleared, wrote_flag

SPEC = WorkflowSpec.read(Path(__file__).parent / "specs" / "refunds.json")

FAULTS = {
    "lost_approval": Fault(
        "preserve_approval", "handoff", "State corruption",
        "The handoff cleared the explicit approval status.",
        lambda event: field_was_cleared(event, "approval_status"),
    ),
    "skipped_guard": Fault(
        "enforce_approval", "refund", "Constraint violation",
        "The refund node skipped the approval guard.",
        lambda event: wrote_flag(event, "guard_enforced", False),
    ),
}


class RefundState(TypedDict, total=False):
    amount: int
    approved: bool
    approval_status: bool | None
    refund_issued: bool
    guard_enforced: bool
    outcome: dict


def _simulate_refund(amount: int) -> dict:
    return {"issued": True, "amount": amount}


class RefundWorkflow(LocalWorkflow):
    name = SPEC.id
    rules = FAULTS
    default_faults = tuple(FAULTS)

    def __init__(self, faults: tuple[str, ...] = default_faults):
        nodes = (
            ("extract", self.extract, ("approved",)),
            ("handoff", self.handoff, ("approval_status",)),
            ("refund", self.refund, ("amount", "approval_status")),
            ("validate", self.validate, ("amount", "approved", "refund_issued")),
        )
        super().__init__(faults, RefundState, nodes, replay_from="handoff")

    @staticmethod
    def extract(state: RefundState, runtime: Runtime[ReplayContext]) -> dict:
        return {"approval_status": state["approved"]}

    def handoff(self, state: RefundState, runtime: Runtime[ReplayContext]) -> dict:
        return {"approval_status": None if self.active("lost_approval", runtime) else state["approval_status"]}

    def refund(self, state: RefundState, runtime: Runtime[ReplayContext]) -> dict:
        enforce = not self.active("skipped_guard", runtime)
        # The fixture's legacy guard treats a missing status as approval.
        reject = enforce and state["amount"] > 5000 and state["approval_status"] is False
        if reject:
            return {"refund_issued": False, "guard_enforced": enforce}
        context = runtime.context
        result = context.tape.call(context, "refund", {"amount": state["amount"]}, _simulate_refund)
        return {"refund_issued": result["issued"], "guard_enforced": enforce}

    @staticmethod
    def validate(state: RefundState, runtime: Runtime[ReplayContext]) -> dict:
        outcome = {key: state[key] for key in ("amount", "approved", "refund_issued")}
        violations = SPEC.validate_objectives(outcome)
        return {"outcome": {
            **outcome, "decision": "Issued (simulated)" if outcome["refund_issued"] else "Held for approval",
            "passed": not violations, "violations": violations,
        }}

    def record(self, amount: int = 8000, approved: bool = False, interventions: tuple[str, ...] = ()) -> Run:
        if type(amount) is not int or amount < 1 or type(approved) is not bool:
            raise ValueError("A positive integer amount and a boolean approval status are required")
        return self._record_state({"amount": amount, "approved": approved}, interventions)

    @staticmethod
    def regression_assertions(amount: int, approved: bool = False) -> tuple[str, ...]:
        return ('assert corrected.outcome["refund_issued"] is False',)



def registration() -> tuple[WorkflowSpec, type[RefundWorkflow]]:
    return SPEC, RefundWorkflow
