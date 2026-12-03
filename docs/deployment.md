# 部署指南

## 前置条件

- 内网服务端：Linux x86_64 + Docker / Docker Compose
- Skill 机器：Windows + Python 3.11（Runner 零第三方依赖）
- AI 网关：内网可达的 OpenAI 兼容端点（如 `http://token/inference/v1`）

## 一、离线 wheel（已预置）

`server/wheels/` 目录已包含全部依赖的 wheel，且均为 `py3-none-any`（纯 Python，跨平台跨版本通用），
可直接用于 Python 3.11 的 Docker 镜像，无需在有网机器重新下载。

版本由 `server/requirements.lock.txt` 锁定，与 wheel 一一对应：

| 包 | 版本 |
|---|---|
| Django | 4.2.16 |
| gunicorn | 22.0.0 |
| asgiref | 3.13.0 |
| sqlparse | 0.6.1 |
| packaging | 26.4 |
| whitenoise | 6.8.2 |

> Web UI 的 CSS/JS 由 whitenoise 中间件提供（`DEBUG=0` 下也生效），无需额外部署 nginx。
> 本地模式和 Docker 模式行为一致。

完整性校验（拷贝到内网后可验证）：

```bash
cd server/wheels
shasum -a 256 -c SHA256SUMS.txt
# 预期输出：每个 whl 均为 OK
```

将整个 `skill_control` 目录拷贝到内网服务端即可。

## 二、准备基础镜像（如内网无 Docker Hub）

在有网机器：

```bash
docker pull python:3.11-slim
docker save python:3.11-slim -o python-3.11-slim.tar
```

拷贝到内网后：

```bash
docker load -i python-3.11-slim.tar
```

## 三、构建并启动控制端

```bash
cd skill_control
export SKILLCTRL_SECRET_KEY="$(openssl rand -hex 32)"
docker compose up -d --build
```

验证：

```bash
docker compose ps
curl http://127.0.0.1:8000/
```

两个容器：
- `skill-control-web`：Web UI 和 Runner API，端口 8000
- `skill-control-scheduler`：独立调度进程，避免多 worker 重复触发

## 四、配置 Runner（Windows）

1. 安装 Python 3.11（勾选 Add to PATH）
2. 拷贝 `runner/` 目录到 `C:\skill-control-runner\`
3. 复制 `config.example.yaml` 为 `config.yaml`，编辑：

```yaml
server_url: http://<内网服务端IP>:8000
name: win-runner-01
skills_root: C:\skills
poll_interval: 3
heartbeat_interval: 20
scan_interval: 60
```

多根目录用 `skills_roots`（`|` 分隔），同名 skill 不会被覆盖：

```yaml
skills_root: C:\skills
skills_roots: C:\skills | D:\more-skills | C:\Users\lyp\.workbuddy\skills
```

也可命令行传多路径：`python runner.py --skills-root "C:\skills|D:\more-skills"`。
Runner 在 Web 页面的「Runner」页可编辑名称、机器标识、根目录、启用状态；心跳只更新在线状态，不会覆盖手工编辑。

根目录不必手输：表单里的「选择 / 添加目录」会打开文件夹浏览弹窗，逐层点选即可加入；「已上报」快捷标签可直接点选 Runner 上报过的路径（适合远端机器）。浏览的是**控制端所在机器**的目录，默认可浏览全盘；如需限制范围，设置环境变量 `SKILLCTRL_FOLDER_ROOTS`（多个路径用 `,` 或 `;` 分隔），重启控制端生效。

4. 组织 skill 目录：

```
C:\skills\
├── wechat-copy-illustrator\
│   ├── SKILL.md
│   └── scripts\
└── another-skill\
    └── SKILL.md
```

5. 启动：`python runner.py -c config.yaml` 或双击 `start_runner.bat`

6. 打开 Web UI → Runner 页面，确认状态为「在线」，Skill 页面出现自动发现的 skill。

## 五、环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `SKILLCTRL_SECRET_KEY` | dev-only... | 生产必须修改 |
| `SKILLCTRL_ALLOWED_HOSTS` | `*` | 逗号分隔 |
| `SKILLCTRL_MAX_CONCURRENT` | 4 | 全局并发上限 |
| `SKILLCTRL_TICK` | 2 | 调度轮询间隔（秒） |
| `SKILLCTRL_HEARTBEAT_TIMEOUT` | 60 | Runner 心跳超时 |
| `SKILLCTRL_RETRY_BASE` | 30 | 失败退避基数 |
| `SKILLCTRL_TZ` | Asia/Shanghai | 时区 |

## 六、数据库备份

SQLite 文件在 Docker volume `skill-data` 中：

```bash
docker run --rm -v skill-control_skill-data:/data -v $(pwd):/backup \
  alpine tar czf /backup/skillctrl-backup.tar.gz -C /data .
```

## 七、常见故障

| 现象 | 排查 |
|---|---|
| Runner 显示离线 | 检查 `server_url`、内网防火墙、心跳间隔 |
| Skill 列表为空 | 检查 `skills_root` 路径、每个 skill 是否有 `SKILL.md` |
| 任务一直待执行 | 检查 Runner 是否在线、全局并发上限、互斥组是否被占用 |
| AI 调用失败 | Web UI → AI 配置 → Base URL 与密钥；Runner 日志 |
| 定时任务不触发 | 检查 `next_run_at`、调度容器日志 `docker logs skill-control-scheduler` |

## 八、安全建议

当前按需求未启用鉴权。如需加一层防护，推荐在控制端前放 nginx basic auth，或限制 Docker 端口只绑定内网网卡：

```yaml
ports:
  - "192.168.1.100:8000:8000"
```
