from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

try:
    import pythoncom
    import win32com.client
except ImportError:  # pragma: no cover - exercised only on machines missing pywin32
    pythoncom = None
    win32com = None


CSIDL_DRIVES = 17
FOF_SILENT = 0x0004
FOF_NOCONFIRMATION = 0x0010
FOF_NOCONFIRMMKDIR = 0x0200
FOF_NOERRORUI = 0x0400
DEFAULT_COPY_FLAGS = (
    FOF_SILENT | FOF_NOCONFIRMATION | FOF_NOCONFIRMMKDIR | FOF_NOERRORUI
)


DEFAULT_SOURCES = [
    "DCIM",
    "Pictures",
    "Movies",
    "Download",
    "Documents",
    "Music",
    "Recordings",
    "WhatsApp/Media",
    "Android/media/com.whatsapp/WhatsApp/Media",
    "Android/media/org.telegram.messenger",
    "Android/media/com.zing.zalo",
]


class MtpError(RuntimeError):
    pass


@dataclass
class MtpDevice:
    index: int
    name: str
    path: str
    item: Any


@dataclass
class MtpStorage:
    index: int
    name: str
    path: str
    item: Any


@dataclass
class CopyResult:
    source: str
    destination: Path
    copied: bool
    message: str = ""


def _require_windows_com() -> None:
    if os.name != "nt":
        raise MtpError("MTP copy in this client only works on Windows.")
    if pythoncom is None or win32com is None:
        raise MtpError(
            "Missing pywin32. Install with: pip install -r requirements-client.txt"
        )


def _shell() -> Any:
    _require_windows_com()
    pythoncom.CoInitialize()
    return win32com.client.Dispatch("Shell.Application")


def _items(folder: Any) -> list[Any]:
    try:
        return list(folder.Items())
    except Exception as exc:  # noqa: BLE001 - COM errors are not specific here
        raise MtpError(f"Cannot enumerate Windows Shell folder: {exc}") from exc


def _folder_from_item(item: Any) -> Any | None:
    try:
        return item.GetFolder
    except Exception:
        return None


def _item_name(item: Any) -> str:
    try:
        return str(item.Name)
    except Exception:
        return ""


def _item_path(item: Any) -> str:
    try:
        return str(item.Path)
    except Exception:
        return ""


def _is_filesystem_path(path: str) -> bool:
    return bool(path) and os.path.exists(path)


def list_devices() -> list[MtpDevice]:
    shell = _shell()
    desktop = shell.NameSpace(CSIDL_DRIVES)
    if desktop is None:
        raise MtpError("Cannot open 'This PC' namespace from Windows Shell.")

    devices: list[MtpDevice] = []
    for item in _items(desktop):
        path = _item_path(item)
        name = _item_name(item)
        folder = _folder_from_item(item)
        if not name or folder is None:
            continue

        # Local disks have normal paths like C:\. Android MTP devices normally
        # expose Shell namespace paths and are not regular filesystem entries.
        if _is_filesystem_path(path):
            continue

        devices.append(MtpDevice(len(devices), name, path, item))

    return devices


def wait_for_devices(seconds: int) -> list[MtpDevice]:
    deadline = time.monotonic() + seconds
    while True:
        devices = list_devices()
        if devices or seconds <= 0 or time.monotonic() >= deadline:
            return devices
        time.sleep(2)


def select_device(selector: str | None, wait_seconds: int = 0) -> MtpDevice:
    devices = wait_for_devices(wait_seconds)
    if not devices:
        raise MtpError(
            "No Android/MTP device found. Unlock the phone and choose File transfer/MTP."
        )

    if selector is None:
        return devices[0]

    selector = selector.strip()
    if selector.isdigit():
        index = int(selector)
        for device in devices:
            if device.index == index:
                return device

    lowered = selector.lower()
    matches = [device for device in devices if lowered in device.name.lower()]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        names = ", ".join(f"{device.index}:{device.name}" for device in matches)
        raise MtpError(f"Device selector matched multiple devices: {names}")

    names = ", ".join(f"{device.index}:{device.name}" for device in devices)
    raise MtpError(f"Device '{selector}' not found. Available: {names}")


def list_storages(device: MtpDevice) -> list[MtpStorage]:
    folder = _folder_from_item(device.item)
    if folder is None:
        raise MtpError(f"Cannot open device '{device.name}'.")

    storages: list[MtpStorage] = []
    for item in _items(folder):
        name = _item_name(item)
        if not name:
            continue
        storages.append(MtpStorage(len(storages), name, _item_path(item), item))
    return storages


def select_storage(device: MtpDevice, selector: str | None) -> MtpStorage:
    storages = list_storages(device)
    if not storages:
        raise MtpError(
            f"No storage found inside '{device.name}'. Confirm File transfer/MTP on the phone."
        )

    if selector is None:
        priority_words = ("internal", "phone", "shared", "bộ nhớ", "bo nho")
        for storage in storages:
            if any(word in storage.name.lower() for word in priority_words):
                return storage
        return storages[0]

    selector = selector.strip()
    if selector.isdigit():
        index = int(selector)
        for storage in storages:
            if storage.index == index:
                return storage

    lowered = selector.lower()
    matches = [storage for storage in storages if lowered in storage.name.lower()]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        names = ", ".join(f"{storage.index}:{storage.name}" for storage in matches)
        raise MtpError(f"Storage selector matched multiple storages: {names}")

    names = ", ".join(f"{storage.index}:{storage.name}" for storage in storages)
    raise MtpError(f"Storage '{selector}' not found. Available: {names}")


def _find_child(folder_item: Any, name: str) -> Any | None:
    folder = _folder_from_item(folder_item)
    if folder is None:
        return None
    lowered = name.casefold()
    for child in _items(folder):
        if _item_name(child).casefold() == lowered:
            return child
    return None


def resolve_relative_item(root_item: Any, relative_path: str) -> Any | None:
    parts = [
        part
        for part in relative_path.replace("\\", "/").split("/")
        if part and part not in (".", "..")
    ]
    current = root_item
    for part in parts:
        current = _find_child(current, part)
        if current is None:
            return None
    return current


def _snapshot(path: Path) -> tuple[int, int]:
    if not path.exists():
        return (0, -1)
    if path.is_file():
        try:
            return (1, path.stat().st_size)
        except OSError:
            return (1, -1)

    count = 0
    total_size = 0
    for child in path.rglob("*"):
        try:
            if child.is_file():
                count += 1
                total_size += child.stat().st_size
        except OSError:
            continue
    return count, total_size


def wait_until_stable(
    expected_path: Path,
    settle_seconds: int,
    timeout_seconds: int,
) -> None:
    start = time.monotonic()
    last_snapshot: tuple[int, int] | None = None
    stable_since: float | None = None

    while True:
        now = time.monotonic()
        if timeout_seconds > 0 and now - start > timeout_seconds:
            raise MtpError(
                f"Timed out waiting for Windows Shell copy to finish: {expected_path}"
            )

        snapshot = _snapshot(expected_path)
        if snapshot[1] >= 0 and snapshot == last_snapshot:
            if stable_since is None:
                stable_since = now
            if now - stable_since >= settle_seconds:
                return
        else:
            stable_since = None
            last_snapshot = snapshot

        time.sleep(1)


def copy_shell_item(
    item: Any,
    destination_parent: Path,
    expected_path: Path,
    *,
    show_shell_ui: bool,
    settle_seconds: int,
    timeout_seconds: int,
) -> None:
    destination_parent.mkdir(parents=True, exist_ok=True)
    shell = _shell()
    destination_folder = shell.NameSpace(str(destination_parent))
    if destination_folder is None:
        raise MtpError(f"Cannot open local destination: {destination_parent}")

    flags = 0 if show_shell_ui else DEFAULT_COPY_FLAGS
    destination_folder.CopyHere(item, flags)
    wait_until_stable(expected_path, settle_seconds, timeout_seconds)


def _destination_for_relative(root: Path, relative_path: str) -> tuple[Path, Path]:
    parts = [
        part
        for part in relative_path.replace("\\", "/").split("/")
        if part and part not in (".", "..")
    ]
    if not parts:
        return root, root
    destination_parent = root.joinpath(*parts[:-1]) if len(parts) > 1 else root
    expected_path = destination_parent / parts[-1]
    return destination_parent, expected_path


def copy_sources(
    storage: MtpStorage,
    destination_root: Path,
    sources: Iterable[str],
    *,
    show_shell_ui: bool = False,
    settle_seconds: int = 8,
    timeout_seconds: int = 0,
    progress_callback: Callable[[int, int], None] | None = None,
) -> list[CopyResult]:
    results: list[CopyResult] = []
    source_list = list(sources)
    destination_root.mkdir(parents=True, exist_ok=True)

    for index, source in enumerate(source_list, start=1):
        item = resolve_relative_item(storage.item, source)
        destination_parent, expected_path = _destination_for_relative(
            destination_root, source
        )
        if item is None:
            results.append(
                CopyResult(
                    source=source,
                    destination=expected_path,
                    copied=False,
                    message="not found on device",
                )
            )
            if progress_callback is not None:
                progress_callback(index, len(source_list))
            continue

        copy_shell_item(
            item,
            destination_parent,
            expected_path,
            show_shell_ui=show_shell_ui,
            settle_seconds=settle_seconds,
            timeout_seconds=timeout_seconds,
        )
        results.append(CopyResult(source=source, destination=expected_path, copied=True))
        if progress_callback is not None:
            progress_callback(index, len(source_list))

    return results


def list_top_level(storage: MtpStorage) -> list[str]:
    folder = _folder_from_item(storage.item)
    if folder is None:
        return []
    return sorted(_item_name(item) for item in _items(folder) if _item_name(item))
