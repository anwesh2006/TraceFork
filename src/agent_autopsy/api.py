from pathlib import Path

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import storage
from .demos import DemoRequest, REGISTRY
from .investigation import Experiment, Report, export_workflow_regression, investigate_workflow
from .replay import ReplayUnavailable

WEB = Path(__file__).parent / "web"
app = FastAPI(title="TraceFork", version="0.2.0")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])
app.mount("/static", StaticFiles(directory=WEB), name="static")

@app.get("/", include_in_schema=False)
def dashboard() -> FileResponse:
    return FileResponse(WEB / "index.html")


@app.get("/v1/workflows")
def workflows():
    return [
        {**entry.spec.model_dump(mode="json"), "default_faults": entry.adapter.default_faults}
        for entry in REGISTRY.workflows.values()
    ]


@app.post("/v1/investigations", response_model=Report)
def start_investigation(request: DemoRequest) -> Report:
    workflow = request.make_workflow()
    report = investigate_workflow(workflow, request.input_values(), request.max_experiments)
    storage.save(report, request.model_dump_json(), storage.SavedCheckpoint(
        workflow_version=REGISTRY.get(request.workflow).spec.version,
        checkpoint=workflow.export_checkpoint(),
    ))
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
    request = DemoRequest.model_validate_json(request_json)
    saved = storage.load_checkpoint(investigation_id)
    if saved is not None and REGISTRY.get(report.workflow).spec.version != saved.workflow_version:
        raise HTTPException(status_code=409, detail="The installed workflow version differs from the saved checkpoint")
    try:
        code = export_workflow_regression(report, request.make_workflow(), request.input_values())
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return Response(
        code,
        media_type="text/x-python",
        headers={"Content-Disposition": f'attachment; filename="test_{request.workflow}_regression.py"'},
    )



class ReplayRequest(BaseModel):
    interventions: tuple[str, ...] = ()


@app.post("/v1/investigations/{investigation_id}/replays", response_model=Experiment)
def replay_investigation(investigation_id: str, request: ReplayRequest) -> Experiment:
    report, request_json = _load(investigation_id)
    saved = storage.load_checkpoint(investigation_id)
    if saved is None:
        raise HTTPException(status_code=409, detail="This report has no saved checkpoint")
    try:
        original_request = DemoRequest.model_validate_json(request_json)
        spec = REGISTRY.get(report.workflow).spec
        if spec.version != saved.workflow_version:
            raise ReplayUnavailable("The installed workflow version differs from the saved checkpoint")
        if set(request.interventions) - spec.interventions.keys() or len(set(request.interventions)) != len(request.interventions):
            raise ValueError("Interventions must be distinct registered corrections")
        workflow = original_request.make_workflow()
        workflow.restore_checkpoint(saved.checkpoint, report.original)
        control = workflow.replay()
        result = workflow.replay(request.interventions) if request.interventions else control
    except ReplayUnavailable as error:
        return Experiment(interventions=request.interventions, status="unavailable", detail=str(error))
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return Experiment(
        interventions=request.interventions, status="passed" if result.outcome["passed"] else "failed", run=result,
    )
