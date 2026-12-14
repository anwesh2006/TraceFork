from dataclasses import dataclass
from importlib.metadata import entry_points
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, create_model

from .workflow import LocalWorkflow

Identifier = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
InputValue = StrictInt | StrictStr | StrictBool
TIME_PATTERN = r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$"


class InputField(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    kind: Literal["integer", "time", "boolean", "text"]
    default: InputValue
    min: int | None = None
    max: int | None = None

    def definition(self) -> tuple:
        annotation = {"integer": StrictInt, "time": StrictStr, "boolean": StrictBool, "text": StrictStr}
        constraints = {}
        if self.kind == "integer":
            constraints = {"ge": self.min, "le": self.max}
        elif self.min is not None or self.max is not None:
            raise ValueError("Numeric bounds require an integer input")
        if self.kind == "time":
            constraints["pattern"] = TIME_PATTERN
        return annotation[self.kind], Field(default=self.default, validate_default=True, **constraints)


class Comparison(BaseModel):
    model_config = ConfigDict(extra="forbid")

    field: Identifier
    op: Literal["equals", "greater_than", "at_least"]
    value: InputValue

    def matches(self, values: dict) -> bool:
        actual = values.get(self.field)
        if type(actual) is not type(self.value):
            return False
        if self.op == "equals":
            return actual == self.value
        if self.op == "greater_than":
            return actual > self.value
        return actual >= self.value


class Objective(BaseModel):
    model_config = ConfigDict(extra="forbid")

    violation: Identifier
    when: tuple[Comparison, ...] = ()
    require: Comparison

    def violated(self, values: dict) -> bool:
        if any(type(values.get(condition.field)) is not type(condition.value) for condition in self.when):
            raise ValueError(f"Missing or invalid objective input for {self.violation}")
        return all(condition.matches(values) for condition in self.when) and not self.require.matches(values)


class ResultDisplay(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    path: tuple[Identifier, ...] = Field(min_length=1)
    format: Literal["inr", "text"] = "text"


class WorkflowSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: Identifier
    version: int = Field(ge=1)
    title: str
    inputs: dict[Identifier, InputField]
    result: ResultDisplay
    faults: dict[Identifier, str]
    interventions: dict[Identifier, str]
    nodes: dict[Identifier, str]
    objectives: tuple[Objective, ...] = ()

    @classmethod
    def read(cls, path: Path) -> "WorkflowSpec":
        return cls.model_validate_json(path.read_text(encoding="utf-8"))

    def validate_objectives(self, outcome: dict) -> list[str]:
        return [objective.violation for objective in self.objectives if objective.violated(outcome)]


@dataclass(frozen=True)
class RegisteredWorkflow:
    spec: WorkflowSpec
    adapter: type[LocalWorkflow]
    input_model: type[BaseModel]

    def make(self, faults: tuple[str, ...] | None) -> LocalWorkflow:
        return self.adapter(self.adapter.default_faults if faults is None else faults)


class WorkflowRegistry:
    def __init__(self):
        self.workflows: dict[str, RegisteredWorkflow] = {}

    def register(self, spec: WorkflowSpec, adapter: type[LocalWorkflow]) -> None:
        if spec.id in self.workflows:
            raise ValueError(f"Duplicate workflow: {spec.id}")
        if spec.id != adapter.name or spec.faults.keys() != adapter.rules.keys():
            raise ValueError(f"Workflow {spec.id} must describe the adapter's name and faults")
        if set(spec.interventions) != {rule.intervention for rule in adapter.rules.values()}:
            raise ValueError(f"Workflow {spec.id} must describe the adapter's interventions")

        input_model = create_model(
            f"{adapter.__name__}Inputs",
            __config__=ConfigDict(extra="forbid"),
            **{name: field.definition() for name, field in spec.inputs.items()},
        )
        input_model.model_validate({})
        self.workflows[spec.id] = RegisteredWorkflow(spec, adapter, input_model)

    def get(self, name: str) -> RegisteredWorkflow:
        if name not in self.workflows:
            raise ValueError(f"Unknown workflow: {name}")
        return self.workflows[name]

    def load_installed(self) -> None:
        for plugin in entry_points(group="tracefork.workflows"):
            spec, adapter = plugin.load()()
            self.register(spec, adapter)
