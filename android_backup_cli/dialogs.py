from __future__ import annotations

from pathlib import Path

try:
    import pythoncom
    import win32com.client
except ImportError:  # pragma: no cover
    pythoncom = None
    win32com = None


BIF_RETURNONLYFSDIRS = 0x0001
BIF_NEWDIALOGSTYLE = 0x0040


def choose_folder(title: str = "Choose backup folder") -> Path | None:
    if pythoncom is None or win32com is None:
        return None

    pythoncom.CoInitialize()
    shell = win32com.client.Dispatch("Shell.Application")
    folder = shell.BrowseForFolder(
        0,
        title,
        BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE,
        0,
    )
    if folder is None:
        return None

    path = str(folder.Self.Path)
    return Path(path) if path else None
