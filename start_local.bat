@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo  Skill 控制台 - 本地模式
echo ============================================
echo.
python start_local.py %*
if errorlevel 1 (
  echo.
  echo 启动失败，请检查上方错误信息。
  pause
)
