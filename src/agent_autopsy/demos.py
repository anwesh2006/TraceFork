from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .registry import InputValue, WorkflowRegistry, WorkflowSpec
from .scheduling import SchedulingWorkflow
from .shopping import ShoppingWorkflow

SPEC_PATH = Path(__file__).parent / "specs"
REGISTRY = WorkflowRegistry()
for adapter in (ShoppingWorkflow, SchedulingWorkflow):
    REGISTRY.register(WorkflowSpec.read(SPEC_PATH / f"{adapter.name}.json"), adapter)
REGISTRY.load_installed()


class DemoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow: str = "shopping"
    inputs: dict[str, InputValue] = Field(default_factory=dict)
    budget: int | None = None
    start_after: str | None = None
    faults: tuple[str, ...] | None = None
    max_experiments: int = Field(default=16, ge=0, le=16)

    @model_validator(mode="after")
    def check_workflow_options(self) -> Self:
        entry = REGISTRY.get(self.workflow)
        self.input_values()
        if self.faults is not None:
            unknown = set(self.faults) - entry.spec.faults.keys()
            if unknown:
                raise ValueError(f"Unknown {self.workflow} faults: {', '.join(sorted(unknown))}")
            if len(set(self.faults)) != len(self.faults):
                raise ValueError("Faults must be distinct")
        return self

    def input_values(self) -> dict:
        values = self.inputs.copy()
        for key in ("budget", "start_after"):
            value = getattr(self, key)
            if value is not None:
                if key in values:
                    raise ValueError(f"Supply {key} once")
                values[key] = value
        return REGISTRY.get(self.workflow).input_model.model_validate(values).model_dump()

    def make_workflow(self):
        return REGISTRY.get(self.workflow).make(self.faults)
