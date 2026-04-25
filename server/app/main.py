from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from pydantic import BaseModel, Field


STORAGE_ROOT = Path(os.environ.get("STORAGE_ROOT", "/data/backups")).resolve()
BACKUP_TOKEN = os.environ.get("BACKUP_TOKEN", "change-me-please")
CHUNK_SIZE = 1024 * 1024

app = FastAPI(title="Android Backup Receiver", version="0.1.0")


class BackupCreate(BaseModel):
    backup_id: str = Field(min_length=1, max_length=160)
    device_name: str = ""
    storage_name: str = ""
    created_at: str | None = None
    sources: list[str] = Field(default_factory=list)


class BackupComplete(BaseModel):
    backup_id: str = Field(min_length=1, max_length=160)
    completed_at: str | None = None
    uploaded_files: list[dict[str, Any]] = Field(default_factory=list)
    skipped_sources: list[str] = Field(default_factory=list)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _json_default(value: Any) -> str:
    if isinstance(value, Path):
        return str(value)
    return str(value)


def _safe_backup_id(value: str) -> str:
    clean = []
    for char in value.strip():
        if char.isalnum() or char in ("-", "_", "."):
            clean.append(char)
    backup_id = "".join(clean).strip(".")
    if not backup_id:
        raise HTTPException(status_code=400, detail="Invalid backup_id")
    return backup_id


def _safe_relative_path(value: str) -> Path:
    parts = []
    for part in value.replace("\\", "/").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise HTTPException(status_code=400, detail="Path traversal is not allowed")
        parts.append(part)
    if not parts:
        raise HTTPException(status_code=400, detail="Invalid relative_path")
    return Path(*parts)


def _backup_dir(backup_id: str) -> Path:
    clean_id = _safe_backup_id(backup_id)
    path = (STORAGE_ROOT / clean_id).resolve()
    if STORAGE_ROOT not in path.parents and path != STORAGE_ROOT:
        raise HTTPException(status_code=400, detail="Invalid backup path")
    return path


def require_auth(authorization: str | None = Header(default=None)) -> None:
    expected = f"Bearer {BACKUP_TOKEN}"
    if not authorization or authorization != expected:
        raise HTTPException(status_code=401, detail="Unauthorized")


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, default=_json_default),
        encoding="utf-8",
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/backups", dependencies=[Depends(require_auth)])
def create_backup(payload: BackupCreate) -> dict[str, str]:
    backup_dir = _backup_dir(payload.backup_id)
    backup_dir.mkdir(parents=True, exist_ok=True)
    write_json(
        backup_dir / "metadata.json",
        {
            "backup_id": _safe_backup_id(payload.backup_id),
            "device_name": payload.device_name,
            "storage_name": payload.storage_name,
            "created_at": payload.created_at or _now_iso(),
            "sources": payload.sources,
            "server_received_at": _now_iso(),
        },
    )
    return {"status": "created", "backup_id": _safe_backup_id(payload.backup_id)}


@app.post("/api/backups/files", dependencies=[Depends(require_auth)])
async def upload_file(
    backup_id: str = Form(...),
    relative_path: str = Form(...),
    size: int | None = Form(default=None),
    mtime: float | None = Form(default=None),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    backup_dir = _backup_dir(backup_id)
    if not backup_dir.exists():
        raise HTTPException(status_code=404, detail="Backup session does not exist")

    rel_path = _safe_relative_path(relative_path)
    destination = (backup_dir / "files" / rel_path).resolve()
    files_root = (backup_dir / "files").resolve()
    if files_root not in destination.parents and destination != files_root:
        raise HTTPException(status_code=400, detail="Invalid destination")

    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = destination.with_name(f".{destination.name}.part")
    sha256 = hashlib.sha256()
    bytes_written = 0

    with tmp_path.open("wb") as handle:
        while True:
            chunk = await file.read(CHUNK_SIZE)
            if not chunk:
                break
            bytes_written += len(chunk)
            sha256.update(chunk)
            handle.write(chunk)

    if size is not None and bytes_written != size:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=400,
            detail=f"Size mismatch: expected {size}, received {bytes_written}",
        )

    tmp_path.replace(destination)
    if mtime is not None:
        os.utime(destination, (mtime, mtime))

    return {
        "status": "uploaded",
        "relative_path": rel_path.as_posix(),
        "size": bytes_written,
        "sha256": sha256.hexdigest(),
    }


@app.post("/api/backups/complete", dependencies=[Depends(require_auth)])
def complete_backup(payload: BackupComplete) -> dict[str, str]:
    backup_dir = _backup_dir(payload.backup_id)
    if not backup_dir.exists():
        raise HTTPException(status_code=404, detail="Backup session does not exist")

    write_json(
        backup_dir / "manifest-client.json",
        {
            "backup_id": _safe_backup_id(payload.backup_id),
            "completed_at": payload.completed_at or _now_iso(),
            "uploaded_files": payload.uploaded_files,
            "skipped_sources": payload.skipped_sources,
            "server_completed_at": _now_iso(),
        },
    )
    return {"status": "completed", "backup_id": _safe_backup_id(payload.backup_id)}

