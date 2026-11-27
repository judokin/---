@echo off
cd /d "%~dp0"
if exist ".venv-image-manager\Scripts\python.exe" (
    ".venv-image-manager\Scripts\python.exe" -m image_version_manager.image_version_manager_server --open-browser
) else (
    python -m image_version_manager.image_version_manager_server --open-browser
)
pause
