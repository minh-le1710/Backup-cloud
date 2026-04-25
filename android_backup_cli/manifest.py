from __future__ import annotations

import json
import platform
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def safe_name(value: str) -> str:
    allowed = []
    for char in value.strip():
        if char.isalnum() or char in ("-", "_", "."):
            allowed.append(char)
        elif char.isspace():
            allowed.append("-")
    name = "".join(allowed).strip("-._")
    return name or "android-device"


def make_backup_id(device_name: str) -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{safe_name(device_name)}"


@dataclass
class UploadedFile:
    relative_path: str
    size: int
    sha256: str | None = None
    mtime: float | None = None


@dataclass
class BackupManifest:
    backup_id: str
    device_name: str
    storage_name: str
    local_root: str
    created_at: str = field(default_factory=utc_now_iso)
    completed_at: str | None = None
    sources: list[str] = field(default_factory=list)
    uploaded_files: list[UploadedFile] = field(default_factory=list)
    skipped_sources: list[str] = field(default_factory=list)
    client: dict[str, Any] = field(
        default_factory=lambda: {
            "platform": platform.platform(),
            "python": platform.python_version(),
        }
    )

    def complete(self) -> None:
        self.completed_at = utc_now_iso()

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = asdict(self)
        path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

