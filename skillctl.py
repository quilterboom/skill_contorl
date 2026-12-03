#!/usr/bin/env python3
"""项目根目录 CLI 入口：自动使用 server/.venv 的 Python。

用法：
    python skillctl.py list schedules
    python skillctl.py schedule add --name 日报 --skill <skill-id> --cron "0 9 * * 1-5"
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SERVER = ROOT / "server"
CLI = SERVER / "skillctl.py"

venv_python = SERVER / ".venv" / "bin" / "python"
if not venv_python.exists():
    venv_python = SERVER / ".venv" / "Scripts" / "python.exe"

python = str(venv_python) if venv_python.exists() else sys.executable
sys.exit(subprocess.call([python, str(CLI), *sys.argv[1:]]))
