@echo off
REM JD workspace cleanup launcher. Double-click to run the interactive cleaner.
REM Keep this file pure ASCII: cmd.exe parses .bat under the OEM (GBK) codepage,
REM so UTF-8 Chinese here would garble. The Chinese menu lives in the Python script.
chcp 65001 >nul
set PYTHONUTF8=1
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo [ERROR] venv not found: .venv\Scripts\python.exe
  echo Create it first: python -m venv .venv
  echo Then install deps: .venv\Scripts\python.exe -m pip install -r backend\requirements.txt
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m backend.jobs.workspace_cleanup
echo.
pause
