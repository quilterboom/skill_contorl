# Skill 接入约定

## 目录结构

```
<skills_root>/
└── <每个 skill 一个文件夹>/
    ├── SKILL.md          # 必需，含 frontmatter
    └── scripts/          # 可选，脚本模式入口
```

Runner 只识别含 `SKILL.md` 的子文件夹，忽略隐藏目录（`.` 开头）。

## SKILL.md frontmatter

```yaml
---
name: wechat-copy-illustrator
description: 从腾讯文档读取文案并生成配图
command: python scripts/main.py    # 可选：脚本模式入口
---
```

- `name`：skill 唯一标识（同一 Runner 内），Web UI 显示的名称
- `description`：描述，Web UI 列表展示
- `command`：可选，声明执行命令。有此字段则使用脚本模式

## 执行入口探测顺序

Runner 按以下顺序确定执行方式：

1. **Web UI 覆盖**：Skill 页面填写的「命令覆盖」优先级最高
2. **SKILL.md `command:`**：frontmatter 声明
3. **目录约定脚本**：依次查找
   - `run.bat` / `run.ps1` / `run.sh` / `run.py` / `main.py`
   - `scripts/run.bat` / `scripts/run.py` / `scripts/main.py` / `scripts/run.ps1` / `scripts/run.sh`
4. **Agent 模式**：以上都没有 → 把 SKILL.md 正文作为系统指令，调用 OpenAI 兼容 API 执行

Windows 下 `.bat` 用 `cmd /c`，`.ps1` 用 `powershell -ExecutionPolicy Bypass -File`。

## 注入的环境变量

执行时 Runner 注入以下环境变量，skill 脚本可直接读取：

| 变量 | 说明 |
|---|---|
| `SKILL_PARAMS` | 任务参数 JSON 字符串 |
| `SKILLCTRL_RUN_ID` | 本次执行 run_id |
| `SKILLCTRL_TASK_ATTEMPT` | 第几次尝试 |
| `SKILLCTRL_SERVER_URL` | 控制端地址 |
| `AI_API_NAME` | AI 配置显示名 |
| `AI_API_BASE_URL` | OpenAI 兼容端点 |
| `AI_API_KEY` | 密钥（环境变量名优先） |
| `AI_API_PROTOCOL` | 协议 |
| `AI_MODEL` | 默认模型 |

若 AI 配置中填写了「密钥环境变量名」（如 `AISTACK_API_KEY`），Runner 会额外把密钥写入该变量。

## Agent 模式说明

无脚本入口时，Runner 把 SKILL.md 去掉 frontmatter 后作为用户消息的一部分，连同参数一起发给 Chat Completions API。系统提示要求模型严格按 SKILL.md 指令执行。

**注意**：Agent 模式能否真正完成文件操作、文档回填等动作，取决于你的 AI 网关背后的模型是否具备工具调用能力。当前实现是单轮对话（把 SKILL.md 作为上下文），适合"生成文本/给出操作步骤"类 skill；如果需要多轮工具调用，建议为 skill 编写 `run.py` 脚本走脚本模式。

## 示例：脚本模式 skill

```yaml
# SKILL.md
---
name: daily-report
description: 生成每日报表
command: python scripts/generate.py
---
```

```python
# scripts/generate.py
import os, json
params = json.loads(os.environ["SKILL_PARAMS"])
api_base = os.environ["AI_API_BASE_URL"]
api_key = os.environ["AI_API_KEY"]
print(f"生成报表: {params}")
```

## 示例：Agent 模式 skill

只有 SKILL.md，无脚本。Runner 自动调用 AI：

```yaml
---
name: doc-summarizer
description: 总结文档要点
---
# 文档总结
按以下结构总结……（工作流指令）
```
