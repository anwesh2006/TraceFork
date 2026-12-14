from typing import Literal, Self

from pydantic import BaseModel, Field, model_validator

from .scheduling import SchedulingWorkflow
from .shopping import ShoppingWorkflow

WORKFLOWS = {workflow.name: workflow for workflow in (ShoppingWorkflow, SchedulingWorkflow)}


class DemoRequest(BaseModel):
    workflow: Literal["shopping", "scheduling"] = "shopping"
    budget: int | None = Field(default=None, ge=1, le=10_000_000)
    start_after: str | None = Field(default=None, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    faults: tuple[str, ...] | None = Field(default=None, max_length=4)
    max_experiments: int = Field(default=16, ge=0, le=16)

    @model_validator(mode="after")
    def check_workflow_options(self) -> Self:
        if self.workflow == "shopping" and self.start_after is not None:
            raise ValueError("start_after is only supported by the scheduling workflow")
        if self.workflow == "scheduling" and self.budget is not None:
            raise ValueError("budget is only supported by the shopping workflow")
        if self.faults is not None:
            unknown = set(self.faults) - WORKFLOWS[self.workflow].rules.keys()
            if unknown:
                raise ValueError(f"Unknown {self.workflow} faults: {', '.join(sorted(unknown))}")
            if len(set(self.faults)) != len(self.faults):
                raise ValueError("Faults must be distinct")
        return self

    @property
    def input_value(self) -> int | str:
        if self.workflow == "scheduling":
            return self.start_after or "15:00"
        return self.budget if self.budget is not None else 60_000

    def make_workflow(self):
        adapter = WORKFLOWS[self.workflow]
        return adapter(adapter.default_faults if self.faults is None else self.faults)
