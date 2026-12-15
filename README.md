# AutoCoder v7 🤖

> 基于 LangGraph + MCP 的本地双 Agent 代码协作系统

[![Python](https://img.shields.io/badge/Python-3.11+-blue.svg)](https://www.python.org)
[![LangGraph](https://img.shields.io/badge/LangGraph-0.2+-orange.svg)](https://github.com/langchain-ai/langgraph)
[![MCP](https://img.shields.io/badge/MCP-1.0+-green.svg)](https://modelcontextprotocol.io)

借鉴 Claude Code 与 OpenAI Codex 的工程化设计，本地优先、零数据外泄。

---

## ✨ 当前能力

| 能力 | 说明 |
|------|------|
| **统一多终端入口** | 交互 REPL / `-p` 非交互 / `text·json·stream-json` 输出 / Slash 命令 / 会话恢复；macOS·Linux·cmd.exe·PowerShell·CI 管道均可唤起 |
| **Architect-Coder 双 Agent** | Architect 规划+审查，Coder 执行+写码，物理阻断角色越界 |
| **15 个 MCP 工具** | 文件读写/搜索/批量操作/移动删除/Git/Shell，完整沙箱隔离 |
| **Web Search** | Bing + DuckDuckGo 双引擎，0.5s 返回标题+URL+摘要 |
| **PlannerGuard 确定性执行** | 弱模型补偿，中文自然语言 delegation 自动转 tool_call |
| **Harness 6 层执行闭环** | Schema校验→权限检查→去重→PreHook→执行→自愈→审计 |
| **上下文跟踪 (FileTracker)** | 已读去重/修改检测/stale 标记，防止重复读取 |
| **记忆系统 (Memory)** | 对齐 Codex，每 3 turn 自动摘要压缩 |
| **Token 管理** | 32K 上下文窗口，70% 软压缩 / 85% 硬限制 |
| **15 条安全规则** | rm -rf 拦截 / eval/pickle/subprocess 注入检测 / 硬编码密钥警告 |
| **三级沙箱** | read_only / workspace_write / full_access |
| **Web 客户端** | FastAPI + SSE + React/Vite：会话列表 / 角色化消息流 / 工具卡片 / Token 与文件面板，与 CLI 共用同一入口与事件协议 |
| **审批门禁 / 快照回滚** | 删除文件与危险命令需审批（CLI 交互 y/N、Web 弹窗）；写操作前自动快照，可一键回滚 |
| **可插拔内核 / 评测** | `core/` 通用 AgentLoop、SandboxExecutor、Policy、外部 MCP Client、定时任务与 `--eval` 评测报告 |

---

## 🏗️ 架构

```
User Input
    ↓
🏛️ Architect (gemma4:32k)  ── 规划 → 搜索 → 审查 ── 不写代码
    ↓ DELEGATE TO CODER
💻 Coder (gemma4:32k)       ── 执行工具 → 写代码 → 返回报告
    ↓ tool_calls
🛡️ Harness 闭环             ── Schema → 权限 → Hook → 执行 → 自愈 → 审计
    ↓
🔧 MCP Server               ── 15 个沙箱工具 + Web Search
    ↓ ToolMessage
📋 Coder Report (确定性)     ── 结构化结果，不传完整文件内容
    ↓
🏛️ Architect                ── 读文件审查 → 修复 → 完成
```

---

## 🚀 快速开始

```bash
# 1. 环境（Python 3.11+，推荐独立虚拟环境）
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# 2. 配置 .env（任何 OpenAI 兼容接口都可以）
cp .env.example .env
# 编辑 .env，填入 LLM_BASE_URL / LLM_API_KEY / ARCHITECT_MODEL / CODER_MODEL

# 3. 运行（任选其一，不再要求必须在仓库根目录）
./bin/autocoder                          # macOS / Linux / Git Bash / WSL
./bin/autocoder.command                  # macOS Finder 双击启动（.command）
bin\autocoder.cmd                        # Windows cmd.exe
bin\autocoder.ps1                        # PowerShell
.venv/bin/python -m autocoder.cli        # 直接用模块入口
.venv/bin/python -m autocoder.main       # 旧入口，等价转发（兼容保留）
```

> 把 `bin/` 目录加入 `PATH` 后，在**任意目录**执行 `autocoder` 即可唤起交互。
> 启动器从自身位置反推项目根，工作区默认锚定项目根，不再随 CWD 漂移。
> macOS 上支持 `ln -s .../bin/autocoder /usr/local/bin/autocoder` 符号链接启动，
> 并会自动查找 `.venv`、Homebrew（`/opt/homebrew/bin`）和 python.org 的 Python 3.11+。
> 源码平铺在仓库根目录，统一以 `autocoder.*` 导入；`autocoder/__init__.py`
> 会把包搜索路径指回根目录，无需再复制一层源码。

### .env 配置

本地 Ollama：

```env
LLM_BASE_URL=http://localhost:11434/v1
LLM_API_KEY=ollama
ARCHITECT_MODEL=gemma4:32k
CODER_MODEL=gemma4:32k
```

或云端 OpenAI 兼容接口（示例为 LongCat）：

```env
LLM_BASE_URL=https://api.longcat.chat/openai/v1
LLM_API_KEY=<你的 API Key>
ARCHITECT_MODEL=LongCat-2.5
CODER_MODEL=LongCat-2.5
```

公共项：

```env
MODEL_CONTEXT_WINDOW=32768
WORKSPACE_DIR=./workspace
AUTOCODER_SANDBOX=workspace_write

# 代理（可选，用于 DDG 搜索）
PROXY=http://127.0.0.1:7890
```

---

## 🧭 统一入口（多终端 / 多模式）

入口层 `cli/` 把「怎么启动、怎么交互、输出给谁看」与 Agent 引擎解耦，
复用 `runtime/` 的通用运行时（`AgentEngine` + 结构化事件流），CLI 与 Web 共用同一套装配。
设计参考 Claude Code、OpenAI Codex CLI、Gemini CLI 的入口约定。

### 三种运行模式

| 模式 | 触发方式 | 行为 |
|------|----------|------|
| 交互 REPL | `autocoder` / `autocoder "初始任务"` / `autocoder -i "..."` | 保持会话，支持 slash 命令、输入排队（steering） |
| 非交互 | `-p "任务"` / `--no-interactive` / stdin 非 TTY | 执行完打印结果并退出，适用于脚本、CI、Git Hook |
| 结构化查询 | `--version` / `--doctor` / `--list-sessions` | 不启动引擎，直接返回 |

### 常用命令

```bash
# 交互
autocoder
autocoder "分析项目结构"
autocoder --model LongCat-2.5 --sandbox read_only

# 一次性任务（进度写 stderr，结果写 stdout，可安全重定向/管道）
autocoder -p "解释 src/main.py"
cat error.log | autocoder -p "定位根因"
autocoder -p "列出 TODO" --output-format json | jq .result
autocoder -p "重构" --output-format stream-json
autocoder -p "总结" --output-last-message result.txt

# 流式多轮输入（Claude Code 风格 JSONL）
printf '%s\n' '{"type":"user","text":"第一步"}' '{"type":"user","text":"第二步"}' \
  | autocoder -p --input-format stream-json --output-format stream-json

# 会话
autocoder -c "继续上一轮"                  # 恢复当前工作目录最近的会话
autocoder --resume <session-id> -p "补测试"
autocoder --list-sessions
autocoder --session-id review-2026 -p "只做审查"
autocoder --no-session-persistence -p "临时任务"

# 自检
autocoder --doctor                          # 环境 + 终端能力 + 依赖，不连 LLM

# 批量评测（JSON / JSONL 用例，输出成功率 / 步数 / 耗时）
autocoder --eval cases.json
```

### 扩展配置（可选）

- **审批**：默认对 `mcp_delete_file` 与危险 bash（`rm -rf` 等）要求确认；非交互
  环境（`-p` / CI）无审批通道时 fail-closed 拒绝。
- **外部 MCP**：在 `<workspace>/.autocoder/mcp.json` 配置
  `{"servers": {"name": {"command": "...", "args": [...], "env": {...}}}}`，引擎启动时
  自动连接并把其工具并入工具集（也可用环境变量 `AUTOCODER_MCP_CONFIG` 指定路径）。
- **定时任务**：`CliAgentEngine.add_schedule(spec, prompt)` 支持 `@every 30m`、
  `*/5 * * * *` 等，持久化到 `.autocoder/schedules.json` 并随引擎启动恢复。
- **快照 / 轨迹**：Web 右侧面板可手动打快照/回滚，写操作前也会自动快照；
  `/api/sessions/{sid}/trace`、`/trace/replay`、`/trace/export`、`/trace/fork` 提供轨迹查询、导出与 Fork。

### 输出格式与退出码

| `--output-format` | 说明 |
|-------------------|------|
| `text`（默认） | 仅最终回复写到 stdout；引擎进度全部走 stderr |
| `json` | 单个 result 对象：`result` `session_id` `num_turns` `total_tool_calls` `duration_ms` `usage` `is_error` |
| `stream-json` | JSONL 事件流：`init` → `prompt` → `message` / `item.*` / `phase` / `usage` → `result` → `final` |

退出码：`0` 成功 · `1` 运行错误 · `42` 参数/输入错误 · `53` 轮次上限 · `130` 用户中断。

### Slash 命令（交互会话内）

输入 `/` 查看全部。只读命令（`/help` `/status` `/cost` `/history` `/sessions`
`/doctor` `/terminal` `/memory` `/skills` `/version`）在 Turn 进行中**立即执行**；
其余命令会排队到当前轮次结束后运行。

| 命令 | 作用 |
|------|------|
| `/help` `/exit` `/clear` | 帮助 / 退出 / 清空上下文并开启新会话 |
| `/model [name]` | 查看或热切换模型（支持 `arch=<n> coder=<n>`） |
| `/sandbox [mode]` `/workspace [path]` | 查看或热切换沙箱 / 工作区 |
| `/compact` | 立即整合记忆 |
| `/status` `/cost` `/history` `/sessions` | 状态 / token 用量 / 输入历史 / 可恢复会话 |
| `/doctor` `/terminal` | 环境自检 / 当前终端能力画像 |

### 多终端适配

| 终端 | 唤起方式 | 说明 |
|------|----------|------|
| macOS / Linux TTY | `./bin/autocoder` 或双击 `autocoder.command` | `prompt_toolkit` 提供输入历史、行编辑；支持符号链接 / Homebrew Python |
| Windows Terminal / PowerShell | `bin\autocoder.ps1` 或 `.cmd` | 自动开启 VT / ConPTY 颜色 |
| 传统 `cmd.exe` | `bin\autocoder.cmd` | 自动降级：朴素 `input()`、emoji→ASCII 标记、ANSI 剥离、UTF-8 安全写入 |
| IDE 集成终端 / CI 管道 | `autocoder -p ...` | 非 TTY 自动进入 headless，不依赖控制序列 |
| 重定向到文件 | `autocoder -p "..." > out.txt` | 进度走 stderr，stdout 只有干净结果 |

环境变量：`NO_COLOR` `FORCE_COLOR` `TERM=dumb` `AUTOCODER_ASCII`
`AUTOCODER_SIMPLE_INPUT` `AUTOCODER_HOME` `AUTOCODER_CONFIG_DIR`。
颜色/emoji 不可用时自动降级，不会因 `cp936` 之类代码页抛 `UnicodeEncodeError`。

> 说明：`--continue` / `--resume` 恢复的是**对话连续性与会话日志**（压缩成
> 一段 SystemRuntime 上下文注入首轮）；LangGraph 目前用进程内 `MemorySaver`，
> 工具缓存 / checkpointer 不跨进程恢复。

---

## 🌐 Web 客户端

基于 **FastAPI + SSE + React/Vite** 的浏览器界面，与 CLI 共用同一套 `AutoCoderApp`
（会话持久化、模型 / 沙箱热切换、事件协议完全一致）。

### 启动

```bash
# 生产模式：构建前端 + FastAPI 单端口（8000）同时托管 UI 与 API
./bin/autocoder-web
./bin/autocoder-web --open       # 启动后自动打开浏览器（macOS/Linux）
bin\autocoder-web.cmd            # Windows
PORT=9000 ./bin/autocoder-web    # 自定义端口

# 开发模式：后端热重载 + 前端 Vite HMR（两个终端）
./bin/autocoder-web --reload --no-build
cd client/web && npm run dev     # 访问 http://localhost:5173
```

浏览器打开 http://localhost:8000 即可使用。

### 界面

- **左侧**：会话列表（新建 / 切换 / 删除）
- **中间**：角色化消息流（🏛️ Architect / 💻 Coder / 📋 Report）；工具调用卡片可折叠，
  展示参数、结果、耗时与拦截状态
- **顶部**：阶段指示（规划 → 委派 → 执行 → 审查）与当前模型
- **右侧**：Token 进度 / 上下文统计 / 工作区文件浏览 / 长期记忆
- **底部**：输入框（Enter 发送），运行中可「停止」中断当前 turn

### 架构

```
React (Vite)  ──HTTP/SSE──>  FastAPI (client/server)
                              │  每个会话一个 AutoCoderApp（懒启动）
                              ▼
                          cli/app.AutoCoderApp        ← 统一入口层
                              │
                              ▼
                          runtime/engine.AgentEngine  ← 通用运行时
                              │  结构化事件流 runtime/events.AgentEvent
                              ▼
                          LangGraph 状态机 + MCP Server
```

SSE 事件与 CLI 的 `--output-format stream-json` 同源（`runtime.events.AgentEvent`），
前端刷新后通过事件回放恢复上下文；后端 API 亦可被任意第三方客户端复用。

---

## 🎯 使用示例

### 写代码

```text
🧑 You: 写一个番茄钟，页面要模拟星空闪烁特效

🏛️ Architect:
  → rag_search "css starry night animation"
  → DELEGATE TO CODER: Use mcp_write_files to create index.html, style.css, script.js

💻 Coder:
  → mcp_write_files: 3 files, 6KB

🏛️ Architect:
  → mcp_read_file 审查代码
  → DELEGATE TO CODER: Fix style.css use mcp_apply_patch ...

🏛️ Architect: 完成！浏览器打开 index.html 即可看到星空番茄钟
```

### 搜索查资料

```text
🧑 You: 搜索纳斯达克

🏛️ Architect:
  → rag_search "纳斯达克"
  → 返回: Nasdaq官网 / 雪球 / Investing.com 的标题+URL+摘要
```

### 代码审查

```text
🧑 You: 分析项目结构

🏛️ Architect:
  → mcp_list_dir → 列出所有目录和文件
  → mcp_read_file → 逐个读取 Python 文件
  → AST 解析：类/函数/行号（非 LLM 幻觉）
```

---

## 🔧 工具清单 (15 + Web Search)

| 分类 | 工具 |
|------|------|
| 发现 | `list_dir` `read_file` `find_files` `search_files` |
| 创建/编辑 | `write_file` `append_file` `write_files` `apply_patch` `create_directory` |
| 重组 | `move_file` `move_files` `delete_file` |
| Git | `git_status` `git_diff` |
| 执行 | `execute_bash` |
| Web | `rag_search` (Bing 0.5s + DDG 后备，返回标题+URL+摘要) |
| 记忆 | `memories_search` `memories_read` `memories_list` `add_ad_hoc_note` |

---

## 🛡️ 安全机制 (15 条 Hook 规则)

| 规则 | 动作 |
|------|------|
| `rm -rf` / 格式化磁盘 / vim/nano | **block** |
| `subprocess shell=True` / `os.system()` | **warn** |
| `eval()` / `pickle.load()` / `yaml.load()` | **warn** |
| TLS 禁用 / 硬编码密钥 / `.env` 文件写入 | **warn** |

---

## 📁 项目结构

```
autocoder/
├── __init__.py               # 包入口：把 __path__ 指回仓库根（源码平铺）
├── main.py                   # 兼容入口：转发到 autocoder.cli（原 REPL 已迁移）
├── cli/                      # ★ 统一入口层（本次新增）
│   ├── args.py / runner.py   #   参数解析与模式编排
│   ├── console.py            #   终端能力探测 + 输出降级（TTY/颜色/emoji/编码）
│   ├── app.py                #   CLI ↔ AgentEngine 适配、会话、状态快照
│   ├── session.py / input.py #   交互 REPL / 多终端输入读取
│   ├── headless.py           #   text / json / stream-json 输出
│   ├── commands.py           #   Slash 命令注册表
│   ├── sessions.py / paths.py#   会话持久化 / 路径与环境解析
│   └── __main__.py           #   python -m autocoder.cli
├── runtime/                  # 通用运行时：AgentEngine 装配 + 结构化事件协议
├── bin/                      # 跨平台启动器：autocoder / .cmd / .bat / .ps1
├── models/turn.py            # TurnContext / TurnStatus / TurnPhase
├── agent/
│   ├── state_machine.py      # LangGraph 5 节点状态机
│   └── prompts.py            # Architect + Coder System Prompts
├── harness/
│   ├── invoker.py            # 6 层执行闭环引擎
│   ├── permissions.py        # RBAC 4 级权限
│   ├── gateway.py            # 按需工具暴露（省 token）
│   ├── planner_guard.py      # 弱模型补偿 + 搜索触发 + 语义匹配
│   ├── self_heal.py          # 错误自愈建议
│   ├── audit.py / telemetry.py
│   └── schema.py
├── rag/
│   └── retriever.py          # Bing + DDG 双引擎搜索
├── context/
│   ├── file_tracker.py       # 文件读缓存 + stale 检测
│   └── token_tracker.py      # Token 计数 + 自动压缩
├── memory/                   # 对齐 Codex 的记忆系统
├── skills/builtin.py         # 内置技能（删除确认等）
├── orchestrator/hook_engine.py
├── plugins/hooks.json        # 15 条安全规则
├── mcp_server/mcp_server.py  # 15 个 MCP 工具
├── utils/config.py
└── main.py
```

---

## 📝 License

MIT
