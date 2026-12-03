# 本地模式

本地模式用于开发调试和单机使用：**不需要 Docker、不需要远端机器**，在本机同时启动控制端、调度器和 Runner，直接执行本机 `~/.workbuddy/skills/` 下的 skill。

## 启动

```bash
# macOS / Linux
python3 start_local.py

# Windows
start_local.bat          # 双击，或 python start_local.py
```

首次启动自动完成：
1. 在 `server/.venv/` 创建虚拟环境
2. 用 `server/wheels/` 的本地 wheel **离线安装**依赖（不联网）
3. 迁移数据库、收集静态文件
4. 启动三个进程：Web（`127.0.0.1:8000`）、调度器、Runner

打开 <http://127.0.0.1:8000>：
- **Runner** 页面：`local-runner` 显示在线
- **Skill** 页面：自动列出本地 skill（名称取自 SKILL.md 的 `name`）

## 停止

```bash
# 方式一：在运行窗口按 Ctrl+C
# 方式二：另开一个终端
python3 start_local.py --stop
```

停止命令通过 `logs/local.pids` 记录的 PID 精确关闭三个进程，不会误伤其他程序。

## 参数

| 参数 | 说明 | 默认 |
|---|---|---|
| `--port PORT` | Web 服务端口 | 8000 |
| `--skills-root PATH` | skill 根目录，多路径用 `\|` 分隔 | `~/.workbuddy/skills` |
| `--no-runner` | 不启动本机 Runner | — |
| `--no-scheduler` | 不启动调度器 | — |
| `--init` | 只初始化环境后退出 | — |
| `--stop` | 停止所有本地模式进程 | — |

自定义 skill 目录示例：

```bash
python3 start_local.py --skills-root /Users/you/my-skills --port 8080
```

多根目录示例（同名 skill 按根目录序号区分）：

```bash
python3 start_local.py --skills-root "$HOME/.workbuddy/skills|/opt/company-skills"
```

也可以在 Web 的「Runner」页点「选择 / 添加目录」用弹窗点选文件夹，不必手输路径；本地模式下浏览的就是这台机器的目录。

## 配置 AI API

本地模式的 skill 若走 Agent 模式，需要配 AI：

Web UI → **AI 配置** → 新建：
- 显示名称：`AIStack`（或你的名字）
- Base URL：`http://token/inference/v1`（你的内网网关）
- API 密钥：填入或留空保持
- 勾选「设为默认」

Runner 执行时会自动从 `/api/ai-config/` 拉取，注入 `AI_API_BASE_URL` / `AI_API_KEY` / `AI_MODEL` 等环境变量。

## 日志

| 文件 | 内容 |
|---|---|
| `logs/web.log` | Web 服务访问日志 |
| `logs/scheduler.log` | 调度器触发记录 |
| `logs/runner.log` | Runner 心跳、领取、执行输出 |

排查问题时先看 `logs/runner.log`。

## 本地模式 vs Docker 模式

| | 本地模式 | Docker 模式 |
|---|---|---|
| 用途 | 开发调试、单机使用 | 内网服务端长期运行 |
| 控制端 | 本机进程 | Docker 容器 |
| Runner | 本机进程 | 远端机器（如 Windows） |
| skill 目录 | 本机 `~/.workbuddy/skills` | 远端机器的目录 |
| 依赖 | 自动离线装到 `.venv` | 镜像内预置 |

两者共用同一套代码和数据库结构，配置好的定时任务可以直接迁移。

## 常见问题

**Q：端口被占用**
用 `--port` 换端口，或先 `python3 start_local.py --stop`。

**Q：Runner 显示离线**
看 `logs/runner.log`。若首次心跳 Connection refused，脚本已内置端口等待，正常不会出现；若持续失败检查端口和防火墙。

**Q：Skill 列表为空**
确认 `skills_root` 目录下每个 skill 是含 `SKILL.md` 的子文件夹；隐藏目录（`.` 开头）会被忽略。

**Q：想只跑控制台不跑 Runner**
`python3 start_local.py --no-runner`，然后在远端 Windows 跑 `runner/start_runner.bat` 连过来。
