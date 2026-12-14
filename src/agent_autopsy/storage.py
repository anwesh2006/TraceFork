import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from pydantic import BaseModel

from .investigation import Report
from .workflow import CheckpointSnapshot


class SavedCheckpoint(BaseModel):
    workflow_version: int
    checkpoint: CheckpointSnapshot


def _database_path() -> Path:
    return Path(os.environ.get("AGENT_AUTOPSY_DB", ".autopsy/reports.sqlite3"))


@contextmanager
def _connection():
    path = _database_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as database, database:
        database.execute("""
            CREATE TABLE IF NOT EXISTS investigations (
                id TEXT PRIMARY KEY,
                report TEXT NOT NULL,
                request TEXT NOT NULL
            )
        """)
        database.execute("""
            CREATE TABLE IF NOT EXISTS investigation_checkpoints (
                id TEXT PRIMARY KEY,
                checkpoint TEXT NOT NULL
            )
        """)
        yield database


def save(report: Report, request_json: str, saved: SavedCheckpoint | None = None) -> None:
    with _connection() as database:
        database.execute(
            "INSERT INTO investigations VALUES (?, ?, ?)",
            (report.investigation_id, report.model_dump_json(), request_json),
        )
        if saved is not None:
            database.execute(
                "INSERT INTO investigation_checkpoints VALUES (?, ?)",
                (report.investigation_id, saved.model_dump_json()),
            )


def load(investigation_id: str) -> tuple[Report, str] | None:
    with _connection() as database:
        row = database.execute(
            "SELECT report, request FROM investigations WHERE id = ?", (investigation_id,)
        ).fetchone()
    return (Report.model_validate_json(row[0]), row[1]) if row is not None else None



def load_checkpoint(investigation_id: str) -> SavedCheckpoint | None:
    with _connection() as database:
        row = database.execute(
            "SELECT checkpoint FROM investigation_checkpoints WHERE id = ?", (investigation_id,)
        ).fetchone()
    return SavedCheckpoint.model_validate_json(row[0]) if row is not None else None
