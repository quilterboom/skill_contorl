#!/usr/bin/env python3
"""Skill 控制台 Runner —— 部署在 Skill 所在机器（Windows / Python 3.11）。

职责：
  1. 定时心跳注册
  2. 扫描 skill 根目录，解析 SKILL.md frontmatter，上报清单
  3. 轮询领取任务，子进程隔离执行，实时上报日志与结果
  4. 从控制台拉取 AI 配置并注入环境变量

仅依赖标准库（urllib），无需 pip 安装任何包，离线友好。
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen

VERSION = "1.0.0"
DEFAULT_CONFIG = {
    "server_url": "http://127.0.0.1:8000",
    "name": "",
    "skills_root": "",
    "skills_roots": [],
    "poll_interval": 3,
    "heartbeat_interval": 20,
    "scan_interval": 60,
    "log_url": "",
}
ENTRY_CANDIDATES = [
    "run.bat", "run.ps1", "run.sh", "run.py", "main.py",
    "scripts/run.bat", "scripts/run.py", "scripts/main.py",
    "scripts/run.ps1", "scripts/run.sh",
]

# 探测不到脚本入口时的执行模式：交给 AI 按 SKILL.md 指令执行
ENTRY_AGENT = "agent"


class Config(dict):
    def __getattr__(self, key):
        try:
            return self[key]
        except KeyError:
            raise AttributeError(key)


class Client:
    def __init__(self, base_url: str, timeout: int = 15):
        self.base_url = base_url.rstrip("/") + "/"

    def post(self, path: str, payload: dict) -> dict:
        url = urljoin(self.base_url, path.lstrip("/"))
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError) as exc:
            raise RuntimeError(f"请求 {path} 失败: {exc}") from exc

    def get(self, path: str) -> dict:
        url = urljoin(self.base_url, path.lstrip("/"))
        try:
            with urlopen(Request(url), timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (HTTPError, URLError, TimeoutError) as exc:
            raise RuntimeError(f"请求 {path} 失败: {exc}") from exc


def log(msg: str) -> None:
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def parse_frontmatter(text: str) -> dict[str, str]:
    """解析 SKILL.md 顶部 YAML frontmatter 的 key: value（不依赖 PyYAML）。"""
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    block = text[3:end].strip("\n")
    result: dict[str, str] = {}
    for line in block.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, value = line.split(":", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        result[key.strip()] = value
    return result


def detect_entry(skill_dir: Path) -> tuple[str, str]:
    """探测 skill 执行入口。返回 (command, source)。"""
    skill_md = skill_dir / "SKILL.md"
    if skill_md.exists():
        try:
            meta = parse_frontmatter(skill_md.read_text(encoding="utf-8", errors="replace"))
            cmd = meta.get("command", "").strip()
            if cmd:
                return cmd, "frontmatter"
        except OSError as exc:
            log(f"  读取 SKILL.md 失败: {exc}")

    for candidate in ENTRY_CANDIDATES:
        path = skill_dir / candidate
        if not path.exists():
            continue
        suffix = path.suffix.lower()
        if suffix == ".bat":
            return f'cmd /c "{path.name}"', "convention"
        if suffix == ".ps1":
            return f'powershell -NoProfile -ExecutionPolicy Bypass -File "{path.name}"', "convention"
        if suffix == ".sh":
            return f'sh "{path.name}"', "convention"
        if suffix == ".py":
            return f'"{sys.executable}" "{path.name}"', "convention"
    return "", ENTRY_AGENT


def scan_skills(root: Path, root_index: int = 0) -> list[dict[str, Any]]:
    """扫描单个 skill 根目录，上报时携带 root_index 区分多根目录。"""
    if not root.exists():
        log(f"  Skill 根目录不存在: {root}")
        return []
    items = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        skill_md = child / "SKILL.md"
        if not skill_md.exists():
            continue
        try:
            meta = parse_frontmatter(skill_md.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        name = meta.get("name", child.name).strip()
        description = meta.get("description", "").strip()
        command, source = detect_entry(child)
        items.append({
            "name": name,
            "description": description[:5000],
            "path": child.name,
            "command": command,
            "entry_source": source,
            "root_index": root_index,
        })
    return items


def build_env(task: dict, ai_config: dict | None, cfg: Config) -> dict:
    """构造子进程环境变量。"""
    env = os.environ.copy()
    env["SKILLCTRL_RUN_ID"] = task.get("run_id", "")
    env["SKILLCTRL_TASK_ATTEMPT"] = str(task.get("attempt", 0))
    env["SKILLCTRL_SERVER_URL"] = cfg.server_url
    env["SKILL_PARAMS"] = json.dumps(task.get("params", {}), ensure_ascii=False)
    if ai_config:
        env["AI_API_NAME"] = ai_config.get("name", "")
        env["AI_API_BASE_URL"] = ai_config.get("base_url", "")
        env["AI_API_KEY"] = ai_config.get("api_key", "")
        env["AI_API_PROTOCOL"] = ai_config.get("protocol", "")
        env["AI_MODEL"] = ai_config.get("model", "")
        key_env = ai_config.get("api_key_env", "")
        if key_env:
            env[key_env] = ai_config.get("api_key", "")
    return env


def execute_agent(task: dict, skill_dir: Path, ai_config: dict | None) -> tuple[int, str, str]:
    """Agent 模式：把 SKILL.md 作为系统指令，调用 OpenAI 兼容 API 执行。

    适用于没有独立脚本入口、以 SKILL.md 工作流为核心的 skill。
    """
    if not ai_config:
        return -1, "", "Agent 模式需要 AI 配置，但控制台未返回可用配置"

    skill_md = skill_dir / "SKILL.md"
    try:
        instruction = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return -1, "", f"读取 SKILL.md 失败: {exc}"

    # 去掉 frontmatter，只保留指令正文
    if instruction.startswith("---"):
        end = instruction.find("\n---", 3)
        if end > 0:
            instruction = instruction[end + 4:].strip()
    instruction = instruction[:120000]

    params = task.get("params", {}) or {}
    user_prompt = (
        f"请严格按照 SKILL.md 的指令执行 skill「{task.get('skill_name', '')}」。\n"
        f"本次执行参数（JSON）：\n{json.dumps(params, ensure_ascii=False, indent=2)}\n\n"
        f"如果参数不足或需要交互授权，请说明缺失项并以非零状态结束。"
    )

    base_url = ai_config.get("base_url", "").rstrip("/")
    if not base_url:
        return -1, "", "AI 配置的 Base URL 为空"
    endpoint = base_url if base_url.endswith("/chat/completions") else urljoin(base_url + "/", "chat/completions")
    api_key = ai_config.get("api_key", "")
    model = ai_config.get("model", "") or "default"

    payload = json.dumps({
        "model": model,
        "messages": [
            {"role": "system", "content": "你是一个严格按照给定 SKILL.md 指令执行任务的助手。只输出执行结果和必要说明。"},
            {"role": "user", "content": f"# SKILL.md 指令\n\n{instruction}\n\n---\n\n{user_prompt}"},
        ],
        "temperature": 0.2,
    }, ensure_ascii=False).encode("utf-8")

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    log(f"  Agent 模式调用 AI: {endpoint} (model={model})")
    req = Request(endpoint, data=payload, headers=headers, method="POST")
    try:
        with urlopen(req, timeout=int(task.get("timeout_seconds", 3600))) as resp:
            result = json.loads(resp.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError) as exc:
        detail = ""
        if isinstance(exc, HTTPError):
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:2000]
            except Exception:
                pass
        return -1, "", f"AI 调用失败: {exc} {detail}"

    try:
        content = result["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return -1, json.dumps(result, ensure_ascii=False)[:50000], "AI 响应格式异常"

    output = (
        f"=== Agent 调用结果 ===\n模型: {model}\n"
        f"用量: {json.dumps(result.get('usage', {}), ensure_ascii=False)}\n\n"
        f"{content}\n"
    )
    return 0, output, ""


def execute_task(task: dict, cfg: Config, skill_root: Path, client: Client) -> tuple[int, str, str]:
    """执行单个任务。返回 (exit_code, log_text, error)。"""
    run_id = task.get("run_id", "")
    skill_dir = skill_root / task.get("skill_path", "")
    command = task.get("entry_command", "").strip()

    if not skill_dir.exists():
        return -1, "", f"Skill 目录不存在：{skill_dir}"

    try:
        ai_resp = client.get("/api/ai-config/")
        ai_config = ai_resp.get("config") if ai_resp.get("ok") else None
    except RuntimeError as exc:
        ai_config = None
        log(f"  拉取 AI 配置失败: {exc}")

    if not command:
        # 无脚本入口 → Agent 模式（SKILL.md 指令 + AI API）
        log(f"  未探测到脚本入口，使用 Agent 模式")
        return execute_agent(task, skill_dir, ai_config)

    env = build_env(task, ai_config, cfg)
    timeout = int(task.get("timeout_seconds", 3600))
    use_shell = os.name == "nt" or any(ch in command for ch in ("|", "&&", ">", "<"))
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

    log(f"  执行: {command} (cwd={skill_dir}, timeout={timeout}s)")
    started = time.time()
    try:
        argv = command if use_shell else shlex.split(command)
        process = subprocess.Popen(
            argv,
            cwd=str(skill_dir),
            env=env,
            shell=use_shell,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **kwargs,
        )
    except OSError as exc:
        return -1, "", f"启动子进程失败: {exc}"

    lines: list[str] = []
    timed_out = False

    def reader():
        assert process.stdout is not None
        for line in process.stdout:
            lines.append(line)
            if cfg.log_url:
                try:
                    client.post("/api/tasks/log/", {"run_id": run_id, "chunk": line})
                except RuntimeError:
                    pass

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()

    while process.poll() is None:
        if time.time() - started > timeout:
            timed_out = True
            log("  超时，终止进程")
            _terminate(process)
            break
        # 检查取消标记：服务端取消后任务仍为 running 但会被移出，这里简单依赖超时
        time.sleep(0.5)

    thread.join(timeout=5)
    if timed_out:
        return -1, "".join(lines), f"执行超过 {timeout} 秒"
    return process.returncode or 0, "".join(lines), ""


def _terminate(process: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            process.terminate()
        else:
            os.killpg(process.pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        pass
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        try:
            process.kill()
        except OSError:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Skill 控制台 Runner")
    parser.add_argument("-c", "--config", default="config.yaml", help="配置文件路径")
    parser.add_argument("--server", help="覆盖 server_url")
    parser.add_argument("--name", help="覆盖 Runner 名称")
    parser.add_argument("--skills-root", help="覆盖 skill 根目录")
    parser.add_argument("--once", action="store_true", help="只领取执行一次后退出（调试用）")
    parser.add_argument("--version", action="version", version=f"runner {VERSION}")
    args = parser.parse_args()

    cfg = load_config(args.config)
    if args.server:
        cfg.server_url = args.server
    if args.name:
        cfg.name = args.name
    if args.skills_root:
        args.skills_root = args.skills_root.strip()
        if "|" in args.skills_root or "," in args.skills_root:
            # 命令行也支持多根目录 --skills-root "a|b" 或 "a,b"
            sep = "|" if "|" in args.skills_root else ","
            cfg.skills_roots = [p.strip() for p in args.skills_root.split(sep) if p.strip()]
            cfg.skills_root = ""
        else:
            cfg.skills_root = args.skills_root
            cfg.skills_roots = []

    roots_cfg = list(cfg.skills_roots) if cfg.skills_roots else []
    if not roots_cfg and cfg.skills_root:
        roots_cfg = [cfg.skills_root]
    if not cfg.name:
        cfg.name = socket.gethostname()
    if not roots_cfg:
        log("错误：未配置 skills_root 或 skills_roots")
        return 2

    roots = [Path(p).expanduser().resolve() for p in roots_cfg]
    existing_roots = [r for r in roots if r.exists()]
    if not existing_roots:
        log(f"错误：配置的根目录都不存在: {roots}")
        return 2
    client = Client(cfg.server_url)
    log(f"Runner {cfg.name} 启动 | server={cfg.server_url} | 根目录 {len(roots)} 个:")
    for i, r in enumerate(roots):
        log(f"  [{i}] {r}{'  (不存在)' if not r.exists() else ''}")

    last_heartbeat = 0.0
    last_scan = 0.0
    consecutive_errors = 0

    try:
        while True:
            now = time.time()
            try:
                if now - last_heartbeat >= cfg.heartbeat_interval:
                    client.post("/api/heartbeat/", {
                        "name": cfg.name,
                        "machine_id": f"{platform.system()}/{platform.machine()}/{socket.gethostname()}",
                        "skills_root": str(roots[0]) if roots else "",
                        "skills_roots": [str(r) for r in roots],
                    })
                    last_heartbeat = now

                if now - last_scan >= cfg.scan_interval:
                    skills = []
                    for i, r in enumerate(roots):
                        skills.extend(scan_skills(r, root_index=i))
                    resp = client.post("/api/skills/report/", {
                        "runner": cfg.name, "skills": skills,
                    })
                    log(f"  上报 Skill: {len(skills)} 个（新增 {resp.get('created', 0)}，更新 {resp.get('updated', 0)}）")
                    last_scan = now

                resp = client.post("/api/tasks/claim/", {"runner": cfg.name})
                if resp.get("ok") and resp.get("task"):
                    task = resp["task"]
                    log(f"  领取任务 {task['run_id']} / {task['skill_name']}")
                    root_index = int(task.get("root_index", 0) or 0)
                    task_root = roots[root_index] if 0 <= root_index < len(roots) else roots[0]
                    exit_code, output, error = execute_task(task, cfg, task_root, client)
                    timed_out = "超过" in error and "秒" in error
                    try:
                        result = client.post("/api/tasks/finish/", {
                            "runner": cfg.name,
                            "run_id": task["run_id"],
                            "exit_code": exit_code,
                            "log_text": output[:500000],
                            "error": error[:20000],
                            "timed_out": timed_out,
                        })
                        log(f"  任务完成，状态={result.get('status')}，重试={result.get('retry_scheduled')}")
                    except RuntimeError as exc:
                        log(f"  上报结果失败: {exc}")
                    if args.once:
                        return 0
                else:
                    reason = resp.get("reason", "")
                    if reason and reason != "暂无待执行任务":
                        log(f"  领取失败: {reason}")
                    if args.once:
                        return 1
                consecutive_errors = 0
            except RuntimeError as exc:
                consecutive_errors += 1
                log(f"  错误（连续 {consecutive_errors} 次）: {exc}")
                if consecutive_errors >= 10:
                    log("  连续错误过多，等待 30 秒后重试")
                    time.sleep(30)
                    consecutive_errors = 0

            time.sleep(cfg.poll_interval)
    except KeyboardInterrupt:
        log("收到中断，退出")
        return 0


def load_config(path: str) -> Config:
    """轻量 YAML 配置读取（key: value，无需 PyYAML）。"""
    config = Config(DEFAULT_CONFIG)
    config_file = Path(path)
    if not config_file.exists():
        return config
    for raw in config_file.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip()
        value = value.strip().strip("'\"")
        if not key or not value:
            continue
        if key == "skills_roots":
            # 支持两种写法：
            #   skills_roots: ["/path/a", "/path/b"]
            #   skills_roots: /path/a | /path/b
            raw = value.strip()
            if raw.startswith("[") and raw.endswith("]"):
                parts = [p.strip().strip("'\"") for p in raw[1:-1].split(",")]
            else:
                parts = [p.strip().strip("'\"") for p in raw.split("|")]
            config["skills_roots"] = [p for p in parts if p]
            continue
        if key == "poll_interval" or key == "heartbeat_interval" or key == "scan_interval":
            try:
                config[key] = float(value)
            except ValueError:
                log(f"配置项 {key} 不是数字，忽略")
        else:
            config[key] = value
    return config


if __name__ == "__main__":
    sys.exit(main())
