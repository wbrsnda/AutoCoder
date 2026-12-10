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
│   ├── loop.py          # Observe→Plan→Act→Verify→Reflect
│   ├── harness.py       # 执行闭环
│   ├── providers.py     # LLMProvider / Router / Failover
│   ├── budget.py        # 预算
│   ├── policy/          # hooks + approval
│   ├── snapshot.py      # 快照回滚
│   ├── tools/           # Tool 协议 + Registry + 内置工具
│   └── sandbox/         # 沙箱执行器
├── agents/          # architect / coder / subagent / registry
├── runtime/         # engine（装配）+ runtime（门面）+ orchestrator
├── store/           # events / sessions / memory / skills / schedule / trace / eval
├── cli/ client/ bin/
```

## 5. 阶段路线

- **Phase 1（MVP 闭环 + 可插拔接口）**：`core/` 接口骨架 + 现有 engine/state_machine 适配；`ToolRegistry` / `LLMProvider` / `Budget`；流式事件统一；CLI/Web 端到端；单测 + 集成测。
- **Phase 2（记忆 / Skills / 安全回滚）**：分层上下文、持久记忆检索、Skills 渐进披露、审批门禁、快照回滚、轨迹回放与 Fork。
- **Phase 3（多 Agent / 调度 / MCP）**：Subagent 角色与并行编排、外部 MCP Client、cron / 后台任务。
- **Phase 4（可观测 / 评测）**：轨迹导出与可视化、评测 Harness（批量任务、成功率 / 步数 / 耗时统计）。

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
