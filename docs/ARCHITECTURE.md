# Universal Autonomous Agent Runtime & Harness — 架构设计

> 目标：一套可插拔、可持久、可观测、可评测的通用自主 Agent 系统。
> 分支：`feature/universal-agent-runtime`（最终集成分支）。

## 1. 设计原则

1. **接口与实现分离**：内核只定义 Protocol/ABC，具体实现可替换（Provider、Tool、Sandbox、Store）。
2. **依赖单向向下**：接口层 → 应用层 → 内核层 → 基础设施，禁止反向依赖。
3. **事件驱动**：一切执行进度以结构化事件（`CliEvent` / `AgentEvent`）对外暴露，供 CLI/Web/评测消费。
4. **安全前置**：所有副作用工具必须过 Policy/Approval；高危操作可拦截/确认。
5. **可回放**：完整轨迹落盘，支持回放、Fork 与自动化评测。

## 2. 分层

```
接口层   cli/ · client/ · client/server      表现层，可替换
  ↓
应用层   runtime/  AgentRuntime · Session · Orchestrator · SubagentRunner
  ↓
内核层   core/   loop · harness · tools · sandbox · providers · policy · snapshot · budget
  ↓
基础设施  store/  events · sessions · memory · skills · schedule · trace · eval
```

## 3. 可插拔接口

| 接口 | 职责 |
|------|------|
| `LLMProvider` | `ainvoke(messages) -> Completion`；`Router` 多模型路由 + 主备 failover |
| `Tool` | `name/schema/run(args, ctx) -> ToolResult`；参数校验、结构化输出、错误分类、超时重试 |
| `ToolRegistry` | 注册 / 发现 / 按意图暴露 |
| `SandboxExecutor` | `local_restricted \| workspace \| container`；统一 `run/read/write` |
| `LoopPolicy` | `max_steps / timeout / token_budget / cost_budget / interrupt / resume` |
| `Hook` / `Policy` | 工具前后置 + 审批门禁（allow / confirm / deny） |
| `SnapshotStore` | `snapshot() / rollback(id)`，文件与状态回滚 |
| `Subagent` | 角色提示 + 隔离上下文 + 结构化返回 |
| `Scheduler` | cron + 后台 async 任务 |
| `TraceSink` | 事件落盘、回放、Fork、评测采样 |

## 4. 目录结构

```
autocoder/
├── core/            # 内核
│   ├── loop.py          # AgentLoop（Observe→Plan→Act→Verify→Reflect）+ 契约
│   ├── adapters.py      # LangChain 工具 / Provider 适配
│   ├── providers.py     # LLMProvider / Failover / tool_calls 提取
│   ├── budget.py        # 预算
│   ├── policy/          # hooks + approval（base.py 引擎、rules.py 默认规则）
│   ├── snapshot.py      # 快照回滚（含新建文件回滚删除）
│   ├── sandbox.py       # SandboxExecutor（workspace / local_restricted / container）
│   └── tools.py         # Tool 协议 + Registry
├── agents/          # architect / coder / subagent（支持工具循环）/ registry
├── runtime/         # engine（装配）+ runtime（AgentRuntime 门面）+ orchestrator
├── store/           # events / sessions / memory / skills / schedule / trace / eval
├── cli/ client/ bin/
```

## 5. 阶段路线（均已落地并接入主链路）

- **Phase 1（MVP 闭环 + 可插拔接口）** ✅：`core/` 接口与 `AgentLoop`（可直接由
  `LLMProvider + ToolRegistry + LoopPolicy + PolicyEngine` 驱动）；`AgentRuntime`
  支持「通用 Loop」与「包装既有引擎」两种模式；`CliAgentEngine` 装配时构建
  `ToolRegistry`；流式事件统一；CLI/Web 端到端。
- **Phase 2（记忆 / Skills / 安全回滚）** ✅：Skills 渐进披露（系统提示只注入
  元数据索引，命中后经 `SkillStore.load_body` 注入正文）；审批门禁（
  `core/policy/rules.py` 默认规则，CLI 交互 y/N 审批、非交互 fail-closed，Web 弹窗
  审批）；写类工具执行前由 `ToolInvoker` 自动打快照并可在 Web/CLI 回滚；轨迹落盘、
  回放、导出与 Fork（`/trace/replay` `/trace/export` `/trace/fork`）。
- **Phase 3（多 Agent / 调度 / MCP）** ✅：`SubagentRunner` 支持多步工具循环、
  白名单与步数/超时限制；外部 MCP Client 通过 `<workspace>/.autocoder/mcp.json`
  （或 `AUTOCODER_MCP_CONFIG`）接入引擎工具；`store.schedule.Scheduler` 支持
  `@every` / `@delay` / `*/N` cron、持久化到 `.autocoder/schedules.json`，并由引擎
  注册 `agent_turn` 处理函数。
- **Phase 4（可观测 / 评测）** ✅：`TraceStore.export/sessions/fork`；`EvalRunner`
  支持 `make_app_runner` 适配真实 `AutoCoderApp`、`load_cases` 读取 JSON/JSONL，
  CLI 通过 `autocoder --eval <file>` 输出成功率 / 步数 / 耗时报告。

## 7. 接入点一览

| 能力 | 接入位置 |
|------|----------|
| 工具注册表 | `CliAgentEngine.tool_registry`（内置 MCP 15 工具 + 外部 MCP） |
| 审批门禁 | `core/policy/rules.py` → CLI `runner._drive` / Web `WebSession.policy_engine` |
| 自动快照 | `ToolInvoker._snapshot_targets` → `SnapshotStore.snapshot`（写操作前） |
| 轨迹 | Web `_run_turn` 落盘到 `TraceStore`，`/trace*` 端点查询/导出/Fork |
| 外部 MCP | `<workspace>/.autocoder/mcp.json` → `MCPClient` + `to_langchain_tool` |
| 定时任务 | `CliAgentEngine.schedule`（`add_schedule` / `list_schedules`） |
| 评测 | `autocoder --eval cases.json`（`store.eval.make_app_runner`） |
| Skills | `skills/builtin.py` 经 `SkillStore` 索引 + 命中加载 |

## 6. 现状资产映射

| 目标能力 | 现有实现 | 复用方式 |
|---|---|---|
| Agent 闭环 | `agent/state_machine.py` + `harness/invoker.py` | 包装进 `core/loop` + `core/harness` |
| 工具层 | `mcp_server/mcp_server.py`（15 工具） | 包装为 `Tool` + `ToolRegistry` |
| 沙箱 | mcp_server 3 级沙箱 | 抽象为 `SandboxExecutor` |
| 上下文/记忆 | `context/`、`memory/` | 接口化后接入 `store/` |
| Skills | `skills/` | 渐进披露接入 `store/skills` |
| 事件 | `runtime/events.py`、`cli/events.py` | 统一到 `store/events` |
| CLI/Web | `cli/`、`client/` | 保持，改接 `AgentRuntime` 门面 |
