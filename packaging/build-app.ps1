# Windows: builds the companion as a stand-alone app: dist\CAD-Git-Companion-<ver>-windows.zip
# Run in PowerShell from the repo:  powershell -ExecutionPolicy Bypass -File packaging\build-app.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..\companion")
py -3 -m venv .venv-build
.\.venv-build\Scripts\pip install -q --upgrade pip
.\.venv-build\Scripts\pip install -q . pyinstaller
$name = "CAD Git Companion"
$ver = .\.venv-build\Scripts\python -c "import cadgit;print(cadgit.__version__)"
.\.venv-build\Scripts\pyinstaller --noconfirm --clean --windowed --name $name `
  --collect-submodules keyring --hidden-import keyring.backends --add-data "cadgit\fusion_addin;cadgit\fusion_addin" `
  --distpath ..\dist\app --workpath ..\build\pyi cadgit\__main__.py
Compress-Archive -Force -Path "..\dist\app\$name" -DestinationPath "..\dist\CAD-Git-Companion-$ver-windows.zip"
Get-ChildItem ..\dist\*.zip
