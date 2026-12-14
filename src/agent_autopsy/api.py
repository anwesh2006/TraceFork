from pathlib import Path

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import storage
from .demos import DemoRequest
from .investigation import Report, export_workflow_regression, investigate_workflow

WEB = Path(__file__).parent / "web"
app = FastAPI(title="TraceFork", version="0.1.0")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"])
app.mount("/static", StaticFiles(directory=WEB), name="static")

@app.get("/", include_in_schema=False)
def dashboard() -> FileResponse:
    return FileResponse(WEB / "index.html")


@app.post("/v1/investigations", response_model=Report)
def start_investigation(request: DemoRequest) -> Report:
    report = investigate_workflow(request.make_workflow(), request.input_value, request.max_experiments)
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
    request = DemoRequest.model_validate_json(request_json)
    try:
        code = export_workflow_regression(report, request.make_workflow(), request.input_value)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return Response(
        code,
        media_type="text/x-python",
        headers={"Content-Disposition": f'attachment; filename="test_{request.workflow}_regression.py"'},
    )
