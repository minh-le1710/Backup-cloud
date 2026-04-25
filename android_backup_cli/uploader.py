from __future__ import annotations

import mimetypes
import http.client
import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Iterator
from urllib.parse import urlsplit


from android_backup_cli.manifest import BackupManifest, UploadedFile, utc_now_iso


class UploadError(RuntimeError):
    pass


@dataclass
class HttpResponse:
    status_code: int
    body: bytes
    headers: dict[str, str]

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> dict[str, object]:
        return json.loads(self.text)


def iter_files(root: Path) -> Iterator[Path]:
    for path in sorted(root.rglob("*")):
        if path.is_file():
            yield path


def _relative_posix(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


class BackupUploader:
    def __init__(
        self,
        server_url: str,
        token: str,
        *,
        timeout_seconds: int = 120,
        retries: int = 3,
    ) -> None:
        self.server_url = server_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.retries = retries
        self.token = token
        if "://" not in server_url:
            server_url = f"http://{server_url}"
        self.parsed_url = urlsplit(server_url.rstrip("/"))
        if self.parsed_url.scheme not in ("http", "https"):
            raise UploadError("Server URL must start with http:// or https://")
        if not self.parsed_url.hostname:
            raise UploadError("Server URL is missing a host")

    def _target(self, path: str) -> str:
        base_path = self.parsed_url.path.rstrip("/")
        return f"{base_path}{path}" or "/"

    def _single_request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        body_factory: Callable[[], bytes | Iterable[bytes] | None] | None = None,
        content_length: int | None = None,
    ) -> HttpResponse:
        connection_cls = (
            http.client.HTTPSConnection
            if self.parsed_url.scheme == "https"
            else http.client.HTTPConnection
        )
        connection = connection_cls(
            self.parsed_url.hostname,
            self.parsed_url.port,
            timeout=self.timeout_seconds,
        )

        request_headers = {
            "Authorization": f"Bearer {self.token}",
            "User-Agent": "android-backup-cli/0.1.0",
        }
        if headers:
            request_headers.update(headers)
        if content_length is not None:
            request_headers["Content-Length"] = str(content_length)

        try:
            connection.putrequest(method, self._target(path))
            for key, value in request_headers.items():
                connection.putheader(key, value)
            connection.endheaders()

            body = body_factory() if body_factory is not None else None
            if isinstance(body, (bytes, bytearray)):
                connection.send(body)
            elif body is not None:
                for chunk in body:
                    if chunk:
                        connection.send(chunk)

            response = connection.getresponse()
            response_body = response.read()
            return HttpResponse(
                status_code=response.status,
                body=response_body,
                headers=dict(response.getheaders()),
            )
        finally:
            connection.close()

    def _request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        body_factory: Callable[[], bytes | Iterable[bytes] | None] | None = None,
        content_length: int | None = None,
    ) -> HttpResponse:
        last_error: Exception | None = None
        for attempt in range(1, self.retries + 1):
            try:
                response = self._single_request(
                    method,
                    path,
                    headers=headers,
                    body_factory=body_factory,
                    content_length=content_length,
                )
                if response.status_code < 500:
                    return response
                last_error = UploadError(
                    f"Server returned {response.status_code}: {response.text[:300]}"
                )
            except OSError as exc:
                last_error = exc

            if attempt < self.retries:
                time.sleep(min(2 * attempt, 10))

        raise UploadError(f"Request failed: {last_error}")

    def check_health(self) -> None:
        response = self._request("GET", "/health")
        if response.status_code != 200:
            raise UploadError(f"Health check failed: {response.status_code}")

    def create_backup(self, manifest: BackupManifest) -> None:
        payload = {
            "backup_id": manifest.backup_id,
            "device_name": manifest.device_name,
            "storage_name": manifest.storage_name,
            "created_at": manifest.created_at,
            "sources": manifest.sources,
        }
        body = json.dumps(payload).encode("utf-8")
        response = self._request(
            "POST",
            "/api/backups",
            headers={"Content-Type": "application/json"},
            body_factory=lambda: body,
            content_length=len(body),
        )
        if response.status_code not in (200, 201):
            raise UploadError(f"Cannot create backup: {response.status_code} {response.text}")

    def _multipart_upload_body(
        self,
        fields: dict[str, str],
        file_path: Path,
        field_name: str,
        content_type: str,
        boundary: str,
        progress_callback: Callable[[int], None] | None,
    ) -> tuple[int, Callable[[], Iterable[bytes]]]:
        def field_part(name: str, value: str) -> bytes:
            return (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode("utf-8")

        filename = file_path.name.replace("\\", "_").replace('"', "_")
        preamble = b"".join(field_part(name, value) for name, value in fields.items())
        preamble += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
        closing = f"\r\n--{boundary}--\r\n".encode("utf-8")
        content_length = len(preamble) + file_path.stat().st_size + len(closing)

        def body() -> Iterable[bytes]:
            yield preamble
            sent = 0
            with file_path.open("rb") as handle:
                while True:
                    chunk = handle.read(1024 * 1024)
                    if not chunk:
                        break
                    sent += len(chunk)
                    if progress_callback is not None:
                        progress_callback(sent)
                    yield chunk
            yield closing

        return content_length, body

    def upload_file(
        self,
        backup_id: str,
        root: Path,
        file_path: Path,
        progress_callback: Callable[[int], None] | None = None,
    ) -> UploadedFile:
        relative_path = _relative_posix(root, file_path)
        stat = file_path.stat()
        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        boundary = f"----androidbackup{uuid.uuid4().hex}"
        content_length, body_factory = self._multipart_upload_body(
            {
                "backup_id": backup_id,
                "relative_path": relative_path,
                "size": str(stat.st_size),
                "mtime": str(stat.st_mtime),
            },
            file_path,
            "file",
            content_type,
            boundary,
            progress_callback,
        )

        response = self._request(
            "POST",
            "/api/backups/files",
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            body_factory=body_factory,
            content_length=content_length,
        )

        if response.status_code not in (200, 201):
            raise UploadError(
                f"Cannot upload {relative_path}: {response.status_code} {response.text}"
            )

        payload = response.json()
        return UploadedFile(
            relative_path=relative_path,
            size=int(payload.get("size", stat.st_size)),
            sha256=str(payload.get("sha256")) if payload.get("sha256") else None,
            mtime=stat.st_mtime,
        )

    def complete_backup(self, manifest: BackupManifest) -> None:
        manifest.complete()
        payload = {
            "backup_id": manifest.backup_id,
            "completed_at": manifest.completed_at or utc_now_iso(),
            "uploaded_files": [
                {
                    "relative_path": item.relative_path,
                    "size": item.size,
                    "sha256": item.sha256,
                    "mtime": item.mtime,
                }
                for item in manifest.uploaded_files
            ],
            "skipped_sources": manifest.skipped_sources,
        }
        body = json.dumps(payload).encode("utf-8")
        response = self._request(
            "POST",
            "/api/backups/complete",
            headers={"Content-Type": "application/json"},
            body_factory=lambda: body,
            content_length=len(body),
        )
        if response.status_code != 200:
            raise UploadError(
                f"Cannot complete backup: {response.status_code} {response.text}"
            )
