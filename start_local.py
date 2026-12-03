#!/usr/bin/env python3
"""本地模式一键启动：控制端 Web + 调度器 + 本机 Runner。

无需 Docker、无需远端机器，三个进程自动管理，Ctrl+C 一起停止。

用法：
    python start_local.py                    # 完整启动
    python start_local.py --port 8080        # 指定端口
    python start_local.py --no-runner        # 只起控制端 + 调度器
    python start_local.py --no-scheduler     # 只起控制端 + Runner
    python start_local.py --skills-root PATH # 覆盖 skill 根目录
    python start_local.py --init             # 只初始化环境后退出

Windows 可直接双击 start_local.bat。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SERVER_DIR = ROOT / "server"
RUNNER_DIR = ROOT / "runner"
VENV_DIR = SERVER_DIR / ".venv"
LOG_DIR = ROOT / "logs"


def venv_python() -> Path:
    if os.name == "nt":
        return VENV_DIR / "Scripts" / "python.exe"
    return VENV_DIR / "bin" / "python"


def log(msg: str) -> None:
    print(f"[start_local] {msg}", flush=True)


def run(cmd: list[str], *, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    log("$ " + " ".join(str(c) for c in cmd))
    return subprocess.run([str(c) for c in cmd], cwd=cwd, check=check)


def ensure_venv() -> Path:
    """创建 venv 并用本地 wheel 离线安装依赖。"""
    python = venv_python()
    if python.exists():
        return python
    log("创建虚拟环境...")
    run([sys.executable, "-m", "venv", str(VENV_DIR)])
    if not python.exists():
        raise RuntimeError("venv 创建失败")

    wheels = SERVER_DIR / "wheels"
    lock = SERVER_DIR / "requirements.lock.txt"
    cmd = [str(python), "-m", "pip", "install", "--no-index"]
    if wheels.exists() and any(wheels.glob("*.whl")):
        cmd += ["--find-links", str(wheels)]
    if lock.exists():
        cmd += ["-r", str(lock)]
    else:
        cmd += ["-r", str(SERVER_DIR / "requirements.txt")]

    log("离线安装依赖（使用本地 wheels）...")
    result = subprocess.run([str(c) for c in cmd], cwd=SERVER_DIR, capture_output=True, text=True)
    if result.returncode != 0:
        log(result.stdout[-3000:])
        log(result.stderr[-3000:])
        raise RuntimeError("依赖安装失败")
    return python


def prepare_config(port: int, skills_root: str | None) -> Path:
    """生成本地 runner 配置（不修改 config.local.yaml 模板）。"""
    template = RUNNER_DIR / "config.local.yaml"
    if not template.exists():
        raise RuntimeError(f"缺少配置模板: {template}")
    text = template.read_text(encoding="utf-8")
    text = text.replace("http://127.0.0.1:8000", f"http://127.0.0.1:{port}")
    if skills_root:
        text = text.replace("~/.workbuddy/skills", skills_root)
    target = RUNNER_DIR / "config.runtime.yaml"
    target.write_text(text, encoding="utf-8")
    return target


def spawn(name: str, cmd: list[str], cwd: Path) -> subprocess.Popen:
    """启动子进程，日志写入 logs/<name>.log。"""
    if not LOG_DIR.exists():
        LOG_DIR.mkdir(parents=True)
    logfile = (LOG_DIR / f"{name}.log").open("w", encoding="utf-8")
    kwargs: dict = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        # 独立进程组：停止子进程时 killpg 不会误伤脚本自身所在的进程组
        kwargs["start_new_session"] = True
    proc = subprocess.Popen(
        [str(c) for c in cmd],
        cwd=cwd,
        stdout=logfile,
        stderr=subprocess.STDOUT,
        **kwargs,
    )
    log(f"启动 {name} (pid={proc.pid})，日志: {LOG_DIR / (name + '.log')}")
    return proc


def _wait_for_port(host: str, port: int, timeout: int = 20) -> None:
    """等待 TCP 端口可连接。"""
    import socket

    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1):
                return
        except OSError:
            time.sleep(0.3)
    log(f"警告：端口 {host}:{port} 在 {timeout}s 内未就绪")


def _respawn(name: str, args, python: Path, runner_config: Path) -> subprocess.Popen | None:
    """重新启动意外退出的子进程。"""
    if name == "web":
        return spawn("web", [python, "manage.py", "runserver", f"127.0.0.1:{args.port}", "--noreload"], SERVER_DIR)
    if name == "scheduler":
        return spawn("scheduler", [python, "manage.py", "run_scheduler"], SERVER_DIR)
    if name == "runner":
        return spawn("runner", [python, str(RUNNER_DIR / "runner.py"), "-c", str(runner_config)], RUNNER_DIR)
    return None


def terminate_all(processes: list[tuple[str, subprocess.Popen]]) -> None:
    for name, proc in processes:
        if proc.poll() is not None:
            continue
        log(f"停止 {name} (pid={proc.pid})...")
        try:
            if os.name == "nt":
                proc.terminate()
            else:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (OSError, ProcessLookupError):
            proc.terminate()
    for _, proc in processes:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except OSError:
                pass


def main() -> int:
    parser = argparse.ArgumentParser(description="本地模式一键启动 Skill 控制台")
    parser.add_argument("--port", type=int, default=8000, help="Web 服务端口（默认 8000）")
    parser.add_argument("--no-runner", action="store_true", help="不启动本机 Runner")
    parser.add_argument("--no-scheduler", action="store_true", help="不启动调度器")
    parser.add_argument("--skills-root", default="", help="覆盖 skill 根目录（默认 ~/.workbuddy/skills）")
    parser.add_argument("--init", action="store_true", help="只初始化环境后退出")
    parser.add_argument("--stop", action="store_true", help="停止所有本地模式进程")
    args = parser.parse_args()

    if args.stop:
        pid_file = LOG_DIR / "local.pids"
        if not pid_file.exists():
            log("没有找到运行中的本地模式进程（logs/local.pids 不存在）")
            return 0
        stopped = 0
        for raw in pid_file.read_text(encoding="utf-8").splitlines():
            raw = raw.strip()
            if not raw.isdigit():
                continue
            pid = int(raw)
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
                else:
                    os.kill(pid, signal.SIGTERM)
                stopped += 1
                log(f"停止进程 {pid}")
            except (OSError, ProcessLookupError):
                pass
        pid_file.unlink(missing_ok=True)
        log(f"已停止 {stopped} 个进程")
        return 0

    python = ensure_venv()
    env = os.environ.copy()
    env.setdefault("SKILLCTRL_SECRET_KEY", "local-dev-secret-change-me")
    env["SKILLCTRL_ALLOWED_HOSTS"] = "127.0.0.1,localhost"

    # 初始化数据库
    run([python, "manage.py", "migrate", "--noinput"], cwd=SERVER_DIR)
    run([python, "manage.py", "collectstatic", "--noinput"], cwd=SERVER_DIR)

    if args.init:
        log("环境初始化完成。")
        return 0

    runner_config = prepare_config(args.port, args.skills_root)
    processes: list[tuple[str, subprocess.Popen]] = []
    interrupted = False

    def handle_stop(*_):
        nonlocal interrupted
        interrupted = True

    signal.signal(signal.SIGINT, handle_stop)
    signal.signal(signal.SIGTERM, handle_stop)

    try:
        web = spawn("web", [python, "manage.py", "runserver", f"127.0.0.1:{args.port}", "--noreload"], SERVER_DIR)
        processes.append(("web", web))

        if not args.no_scheduler:
            sched = spawn("scheduler", [python, "manage.py", "run_scheduler"], SERVER_DIR)
            processes.append(("scheduler", sched))

        if not args.no_runner:
            # 等 Web 端口就绪再启动 Runner，避免首次心跳 Connection refused
            _wait_for_port("127.0.0.1", args.port, timeout=20)
            runner = spawn("runner", [python, str(RUNNER_DIR / "runner.py"), "-c", str(runner_config)], RUNNER_DIR)
            processes.append(("runner", runner))

        if not LOG_DIR.exists():
            LOG_DIR.mkdir(parents=True)
        (LOG_DIR / "local.pids").write_text(
            "\n".join(str(p.pid) for _, p in processes), encoding="utf-8"
        )
        log(f"全部启动完成。打开 http://127.0.0.1:{args.port} 查看控制台")
        log("按 Ctrl+C 停止，或另开终端执行: python start_local.py --stop")

        # 子进程意外退出时自动重启（人为停止时不重启）
        restarts: dict[str, int] = {}
        max_restarts = 5
        while not interrupted:
            time.sleep(1)
            for i, (name, proc) in enumerate(processes):
                if proc.poll() is None:
                    continue
                log(f"警告：{name} 已退出（code={proc.returncode}），查看 {LOG_DIR / (name + '.log')}")
                count = restarts.get(name, 0)
                if count >= max_restarts:
                    log(f"{name} 已重启 {count} 次仍失败，不再重试")
                    continue
                restarts[name] = count + 1
                time.sleep(1)
                # 重新构建命令并启动
                new_proc = _respawn(name, args, python, runner_config)
                if new_proc is None:
                    continue
                processes[i] = (name, new_proc)
                log(f"已自动重启 {name} (pid={new_proc.pid})，第 {restarts[name]} 次")
    finally:
        if interrupted:
            log("收到停止信号，关闭所有进程...")
        terminate_all(processes)
        pid_file = LOG_DIR / "local.pids"
        if pid_file.exists():
            pid_file.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
