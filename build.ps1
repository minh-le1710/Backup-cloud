Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

if (-not (Test-Path ".venv")) {
    python -m venv .venv
}

& .\.venv\Scripts\python.exe -m pip install --upgrade pip
& .\.venv\Scripts\python.exe -m pip install -r requirements-client.txt

& .\.venv\Scripts\python.exe -m PyInstaller `
    --onefile `
    --console `
    --name android-backup `
    --hidden-import pythoncom `
    --hidden-import pywintypes `
    --hidden-import win32timezone `
    --collect-submodules win32com `
    android_backup_cli\cli.py

Write-Host ""
Write-Host "Built: $Root\dist\android-backup.exe"
