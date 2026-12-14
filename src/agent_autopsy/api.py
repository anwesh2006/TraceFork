from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import storage
from .investigation import Report, export_regression, investigate
from .shopping import DEMO_FAULTS

WEB = Path(__file__).parent / "web"
app = FastAPI(title="TraceFork", version="0.1.0")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])
app.mount("/static", StaticFiles(directory=WEB), name="static")

FaultName = Literal["budget_loss", "unbounded_ranking", "wrong_query", "early_stop"]


class InvestigationRequest(BaseModel):
    budget: int = Field(default=60000, ge=1, le=10000000)
    faults: tuple[FaultName, ...] = Field(default=DEMO_FAULTS, max_length=4)
    max_experiments: int = Field(default=16, ge=0, le=16)

    @field_validator("faults")
    @classmethod
    def unique_faults(cls, faults: tuple[FaultName, ...]) -> tuple[FaultName, ...]:
        if len(set(faults)) != len(faults):
            raise ValueError("Faults must be distinct")
        return faults


@app.get("/", include_in_schema=False)
def dashboard() -> FileResponse:
    return FileResponse(WEB / "index.html")


@app.post("/v1/investigations", response_model=Report)
def start_investigation(request: InvestigationRequest) -> Report:
    report = investigate(request.budget, request.faults, request.max_experiments)
    storage.save(report, request.model_dump_json())
    return report


def _load(investigation_id: str) -> tuple[Report, str]:
    stored = storage.load(investigation_id)
    if stored is None:
        raise HTTPException(status_code=404, detail="Investigation not found")
    return stored


@app.get("/v1/investigations/{investigation_id}", response_model=Report)
def get_investigation(investigation_id: str) -> Report:
    report, _ = _load(investigation_id)
    return report


@app.get("/v1/investigations/{investigation_id}/regression")
def regression(investigation_id: str) -> Response:
    report, request_json = _load(investigation_id)
    request = InvestigationRequest.model_validate_json(request_json)
    try:
        code = export_regression(report, request.budget, request.faults)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return Response(
        code,
        media_type="text/x-python",
        headers={"Content-Disposition": 'attachment; filename="test_shopping_regression.py"'},
    )
