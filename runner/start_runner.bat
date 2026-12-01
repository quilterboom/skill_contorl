@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Starting Skill Control Runner...
python runner.py -c config.yaml
if errorlevel 1 (
  echo.
  echo Runner exited with error. Check config.yaml and server URL.
  pause
)
