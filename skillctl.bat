@echo off
setlocal
set "ROOT=%~dp0"
if exist "%ROOT%server\.venv\Scripts\python.exe" (
  "%ROOT%server\.venv\Scripts\python.exe" "%ROOT%server\skillctl.py" %*
) else (
  python "%ROOT%server\skillctl.py" %*
)
exit /b %ERRORLEVEL%
