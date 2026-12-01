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

```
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

### 1. 内网服务端（控制端）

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

## 详细文档

- [部署指南](docs/deployment.md)
- [Skill 接入约定](docs/skill-convention.md)

## 安全提示

当前版本未启用鉴权（按需求），请**只在内网使用**，不要暴露到公网。如需鉴权，可在 nginx 层加 basic auth。
