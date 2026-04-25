from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from android_backup_cli import __version__
from android_backup_cli.dialogs import choose_folder
from android_backup_cli.manifest import BackupManifest, make_backup_id
from android_backup_cli.mtp import (
    DEFAULT_SOURCES,
    MtpError,
    copy_sources,
    list_devices,
    list_storages,
    list_top_level,
    select_device,
    select_storage,
)
from android_backup_cli.uploader import BackupUploader, UploadError, iter_files


DEFAULT_SERVER_URL = "http://85.17.244.13:8050"
DEFAULT_TOKEN = "doi-token-nay"
COPY_PHASE_PERCENT = 70


class PercentProgress:
    def __init__(self) -> None:
        self.last: int | None = None

    def update(self, value: float) -> None:
        percent = max(0, min(100, int(round(value))))
        if percent == self.last:
            return
        sys.stdout.write(f"\r{percent}%")
        sys.stdout.flush()
        self.last = percent

    def finish(self) -> None:
        self.update(100)
        sys.stdout.write("\n")
        sys.stdout.flush()


def _print_devices() -> int:
    devices = list_devices()
    if not devices:
        print("No MTP devices found. Unlock the phone and choose File transfer/MTP.")
        return 1

    for device in devices:
        print(f"[{device.index}] {device.name}")
        try:
            storages = list_storages(device)
        except MtpError as exc:
            print(f"  storage error: {exc}")
            continue
        for storage in storages:
            print(f"  [{storage.index}] {storage.name}")
            top_level = list_top_level(storage)
            if top_level:
                preview = ", ".join(top_level[:20])
                suffix = " ..." if len(top_level) > 20 else ""
                print(f"      {preview}{suffix}")
    return 0


def _default_sources(args: argparse.Namespace) -> list[str]:
    if args.all:
        return list_top_level(args.selected_storage)
    if args.source:
        return args.source
    return DEFAULT_SOURCES


def _resolve_destination(dest: str | None) -> Path | None:
    if dest:
        return Path(dest).expanduser().resolve()
    chosen = choose_folder()
    return chosen.resolve() if chosen is not None else None


def _resolve_token(args: argparse.Namespace) -> str:
    return args.token or os.environ.get("BACKUP_TOKEN") or DEFAULT_TOKEN


def _upload_backup(
    backup_root: Path,
    manifest: BackupManifest,
    server_url: str,
    token: str,
    progress: PercentProgress,
    *,
    start_percent: int = COPY_PHASE_PERCENT,
    end_percent: int = 100,
) -> None:
    uploader = BackupUploader(server_url, token)
    uploader.check_health()
    uploader.create_backup(manifest)

    files = list(iter_files(backup_root))
    sizes = {file_path: file_path.stat().st_size for file_path in files}
    total_bytes = sum(sizes.values())
    uploaded_before_file = 0

    if not files:
        uploader.complete_backup(manifest)
        progress.update(end_percent)
        return

    if total_bytes == 0:
        total_files = len(files)
        for index, file_path in enumerate(files, start=1):
            uploaded = uploader.upload_file(manifest.backup_id, backup_root, file_path)
            manifest.uploaded_files.append(uploaded)
            progress.update(
                start_percent + (index / total_files) * (end_percent - start_percent)
            )
        uploader.complete_backup(manifest)
        progress.update(end_percent)
        return

    for file_path in files:
        def file_progress(sent: int) -> None:
            ratio = (uploaded_before_file + sent) / total_bytes
            progress.update(start_percent + ratio * (end_percent - start_percent))

        uploaded = uploader.upload_file(
            manifest.backup_id,
            backup_root,
            file_path,
            progress_callback=file_progress,
        )
        manifest.uploaded_files.append(uploaded)
        uploaded_before_file += sizes[file_path]
        ratio = uploaded_before_file / total_bytes
        progress.update(start_percent + ratio * (end_percent - start_percent))

    uploader.complete_backup(manifest)
    progress.update(end_percent)


def cmd_list(_args: argparse.Namespace) -> int:
    try:
        return _print_devices()
    except MtpError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


def cmd_backup(args: argparse.Namespace) -> int:
    progress = PercentProgress()
    try:
        destination_parent = _resolve_destination(args.dest)
        if destination_parent is None:
            return 1

        progress.update(0)
        device = select_device(args.device, args.wait_device)
        storage = select_storage(device, args.storage)
        args.selected_storage = storage
        backup_id = args.backup_id or make_backup_id(device.name)
        backup_root = destination_parent / backup_id
        sources = _default_sources(args)

        manifest = BackupManifest(
            backup_id=backup_id,
            device_name=device.name,
            storage_name=storage.name,
            local_root=str(backup_root),
            sources=sources,
        )

        def copy_progress(done: int, total: int) -> None:
            if total <= 0:
                progress.update(COPY_PHASE_PERCENT)
                return
            progress.update((done / total) * COPY_PHASE_PERCENT)

        results = copy_sources(
            storage,
            backup_root,
            sources,
            show_shell_ui=args.show_shell_ui,
            settle_seconds=args.settle_seconds,
            timeout_seconds=args.copy_timeout,
            progress_callback=copy_progress,
        )

        for result in results:
            if not result.copied:
                manifest.skipped_sources.append(result.source)

        manifest_path = backup_root / "backup-manifest.json"
        manifest.write(manifest_path)

        if args.no_upload:
            progress.finish()
            return 0

        token = _resolve_token(args)
        server_url = args.server or os.environ.get("BACKUP_SERVER_URL") or DEFAULT_SERVER_URL
        _upload_backup(backup_root, manifest, server_url, token, progress)
        manifest.write(manifest_path)
        progress.finish()
        return 0
    except (MtpError, UploadError, OSError):
        return 2


def cmd_upload_existing(args: argparse.Namespace) -> int:
    progress = PercentProgress()
    backup_root = Path(args.path).expanduser().resolve()
    if not backup_root.exists() or not backup_root.is_dir():
        return 2

    token = _resolve_token(args)
    backup_id = args.backup_id or backup_root.name
    manifest = BackupManifest(
        backup_id=backup_id,
        device_name=args.device_name or "existing-local-backup",
        storage_name=args.storage_name or "local-folder",
        local_root=str(backup_root),
        sources=[str(backup_root)],
    )
    try:
        progress.update(0)
        server_url = args.server or os.environ.get("BACKUP_SERVER_URL") or DEFAULT_SERVER_URL
        _upload_backup(
            backup_root,
            manifest,
            server_url,
            token,
            progress,
            start_percent=0,
            end_percent=100,
        )
        manifest.write(backup_root / "backup-manifest.json")
        progress.finish()
        return 0
    except (UploadError, OSError):
        return 2


def default_backup_args() -> argparse.Namespace:
    return argparse.Namespace(
        all=False,
        backup_id=None,
        copy_timeout=0,
        dest=None,
        device=None,
        no_upload=False,
        server=os.environ.get("BACKUP_SERVER_URL", DEFAULT_SERVER_URL),
        settle_seconds=8,
        show_shell_ui=False,
        source=None,
        storage=None,
        token=os.environ.get("BACKUP_TOKEN", DEFAULT_TOKEN),
        wait_device=30,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="android-backup",
        description="Copy Android MTP files to Windows and upload them to a backup VPS.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="List connected Android/MTP devices")
    list_parser.set_defaults(func=cmd_list)

    backup_parser = subparsers.add_parser("backup", help="Copy from Android and upload")
    backup_parser.add_argument(
        "--dest",
        help="Local backup parent folder. If omitted, a folder picker opens.",
    )
    backup_parser.add_argument("--backup-id", help="Custom backup folder/session id")
    backup_parser.add_argument("--device", help="Device index or name substring")
    backup_parser.add_argument("--storage", help="Storage index or name substring")
    backup_parser.add_argument(
        "--source",
        action="append",
        help="Relative MTP folder to copy. Can be repeated. Default copies common media folders.",
    )
    backup_parser.add_argument(
        "--all",
        action="store_true",
        help="Copy all top-level folders from the selected storage.",
    )
    backup_parser.add_argument(
        "--wait-device",
        type=int,
        default=30,
        help="Seconds to wait for a phone to appear. Default: 30",
    )
    backup_parser.add_argument(
        "--settle-seconds",
        type=int,
        default=8,
        help="Seconds destination must stay unchanged before considering Shell copy done.",
    )
    backup_parser.add_argument(
        "--copy-timeout",
        type=int,
        default=0,
        help="Hard timeout per source copy in seconds. 0 means no timeout.",
    )
    backup_parser.add_argument(
        "--show-shell-ui",
        action="store_true",
        help="Show Windows copy UI instead of silent Shell copy.",
    )
    backup_parser.add_argument(
        "--server",
        default=os.environ.get("BACKUP_SERVER_URL", DEFAULT_SERVER_URL),
        help=f"Receiver URL. Default: {DEFAULT_SERVER_URL}",
    )
    backup_parser.add_argument(
        "--token",
        default=os.environ.get("BACKUP_TOKEN"),
        help="Receiver token. Can also use BACKUP_TOKEN env var.",
    )
    backup_parser.add_argument(
        "--no-upload",
        action="store_true",
        help="Only copy to the PC, do not upload to VPS.",
    )
    backup_parser.set_defaults(func=cmd_backup)

    upload_parser = subparsers.add_parser(
        "upload-existing",
        help="Upload an already copied local backup folder",
    )
    upload_parser.add_argument("path", help="Local folder to upload")
    upload_parser.add_argument("--backup-id", help="Custom backup/session id")
    upload_parser.add_argument("--device-name", help="Name stored in server metadata")
    upload_parser.add_argument("--storage-name", help="Storage name stored in metadata")
    upload_parser.add_argument(
        "--server",
        default=os.environ.get("BACKUP_SERVER_URL", DEFAULT_SERVER_URL),
        help=f"Receiver URL. Default: {DEFAULT_SERVER_URL}",
    )
    upload_parser.add_argument(
        "--token",
        default=os.environ.get("BACKUP_TOKEN"),
        help="Receiver token. Can also use BACKUP_TOKEN env var.",
    )
    upload_parser.set_defaults(func=cmd_upload_existing)

    return parser


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        return cmd_backup(default_backup_args())

    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
