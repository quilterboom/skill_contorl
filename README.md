# Skill 控制台

内网部署的 Skill 定时调度中枢：把分散在 qwenpaw 等工具里的定时任务收归一处，统一裁决并发与互斥，避免执行打架。

## 它解决什么

| 问题 | 控制台的做法 |
|---|---|
| 多套 cron 各自为政 | 所有定时定义只存在于控制台，单一调度源 |
| 同一个 skill 被重复拉起 | 互斥组 + 领取时 CAS 锁 |
| 并发打爆 AI 网关 | 全局并发上限 + 失败指数退避 |
| 内网不能连外网 | 控制端 Docker 离线镜像；Runner 仅用 Python 标准库 |
| AI API 要自定义 | OpenAI 兼容网关统一配置，控制端与 Runner 共用 |

## 架构

两种运行方式：

```
本地模式（start_local.py）：控制端 + 调度器 + 本机 Runner 三个进程，直连 ~/.workbuddy/skills

Docker 模式（跨机）：
┌─────────────────────┐        内网 HTTP        ┌──────────────────────┐
│  控制端 (Docker)     │  <──────────────────>  │  Runner (Windows)    │
│  Web UI + 调度器     │   pull: 心跳/领取/上报   │  Skill 目录 + AI 调用 │
│  SQLite + AI 配置    │                        │                      │
└─────────────────────┘                        └──────────────────────┘
```

两种执行模式：
- **脚本模式**：SKILL.md 声明 `command:` 或目录内有 `run.py`/`run.bat` → 子进程隔离执行
- **Agent 模式**：无脚本入口 → 把 SKILL.md 作为系统指令，调用 OpenAI 兼容 API 执行

## 快速开始

### 0. 本地模式（开发 / 单机，推荐先试这个）

不用 Docker、不用远端机器，一条命令在本机跑起完整控制台 + 本机 Runner，
直接执行 `~/.workbuddy/skills/` 下的 skill：

```bash
# macOS / Linux
python3 start_local.py

# Windows：双击 start_local.bat，或
python start_local.py
```

打开 `http://127.0.0.1:8000`，Runner 页面会看到 `local-runner` 自动上线，
Skill 页面会列出本地所有 skill。

常用参数：

```bash
python3 start_local.py --port 8080                    # 换端口
python3 start_local.py --skills-root /path/to/skills  # 换 skill 目录
python3 start_local.py --no-runner                    # 只起控制台 + 调度器
python3 start_local.py --no-scheduler                 # 只起控制台 + Runner
python3 start_local.py --init                         # 只初始化环境
python3 start_local.py --stop                         # 停止所有本地进程
```

停止也可直接按 `Ctrl+C`。日志在 `logs/` 目录（web.log / scheduler.log / runner.log）。

脚本会自动：创建 `.venv` → 从 `server/wheels/` 离线装依赖 → 迁移数据库 → 启动三个进程。

### 1. 内网服务端（控制端，Docker 部署）

`server/wheels/` 已预置全部离线 wheel（均为 `py3-none-any`，跨 Linux/Windows 通用），
`server/requirements.lock.txt` 已锁定版本，无需再联网下载。

```bash
# 直接拷贝到内网后构建
docker compose up -d --build

# 打开 http://<服务器IP>:8000
```

wheel 完整性校验（可选）：

```bash
cd server/wheels && shasum -a 256 -c SHA256SUMS.txt
```

### 2. Skill 机器（Runner）

```bash
cd runner
cp config.example.yaml config.yaml
# 编辑 config.yaml：server_url / name / skills_root
python runner.py -c config.yaml
```

Windows 可直接双击 `start_runner.bat`。Runner 零第三方依赖，Python 3.11 即可。

### 3. 配置 AI API

Web UI → AI 配置 → 新建：
- 显示名称：`AIStack`
- 协议：`OpenAI 兼容 (Chat Completions)`
- Base URL：`http://token/inference/v1`
- API 密钥：留空保持当前密钥，或填入新值
- 设为默认：勾选

### 4. 配置定时任务

Web UI → 定时任务 → 新建：
- 选择 Skill、调度类型（Cron/间隔/单次）
- 互斥组：同组任务串行，留空则按 Skill 串行
- 最大重试、超时秒数、参数 JSON
- 页面顶部「今日时间线」按本地时区展开当天所有触发点，已过去的置灰，下一个高亮

### 5. CLI（供其他 AI / 脚本调用）

所有输出都是 JSON：成功 `{"ok": true, "data": ...}`，失败 `{"ok": false, "error": ...}`。
项目根目录的 `skillctl.py` 会自动使用 `server/.venv`：

```bash
# 查询
python skillctl.py list skills
python skillctl.py list schedules --enabled 1
python skillctl.py list tasks --status running
python skillctl.py --compact list schedules         # 单行紧凑输出

# 配置定时任务
python skillctl.py schedule add --name 日报 --skill wechat-copy-illustrator \
  --cron "0 9 * * 1-5" --params '{"topic":"AI"}' --compact
python skillctl.py schedule update 5 --cron "30 10 * * *" --retries 3
python skillctl.py schedule toggle 5
python skillctl.py schedule run 5                    # 立即触发一次
python skillctl.py schedule delete 5

# 手动触发与查看结果
python skillctl.py task run --skill wechat-copy-illustrator --params '{"x":1}'
python skillctl.py task logs <run_id>
python skillctl.py task cancel <task_id>

# 也可以配 Skill / Runner / AI 配置
python skillctl.py skill command 3 --command "python run.py"
python skillctl.py runner edit 1 --roots "C:\skills|D:\more-skills"
python skillctl.py api add --name AIStack --base-url http://token/inference/v1 --default
```

`python skillctl.py <子命令> --help` 查看全部参数；Windows 用 `skillctl.bat`。
CLI 与 Web 共用同一套状态机和互斥锁，不会绕过"执行打架"防护。

## 详细文档

- [本地模式](docs/local-mode.md)
- [部署指南](docs/deployment.md)
- [Skill 接入约定](docs/skill-convention.md)

## 安全提示

当前版本未启用鉴权（按需求），请**只在内网使用**，不要暴露到公网。如需鉴权，可在 nginx 层加 basic auth。
