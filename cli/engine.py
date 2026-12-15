"""
CLI 自包含的 Agent 装配层。

只用仓库**已提交**的原始模块（MCP / HookEngine / 原始 ``build_graph`` /
``TaskScheduler`` + ``EventBus`` / Memory / Harness），不引用任何其它分支或会话
提供的运行时代码。事件由两条通道合成：

- LangChain LLM callback → 实时 ``agent_message``
- ``EventBus`` 生命周期事件 + ``FileTracker`` 工具记录 → turn / tool 事件

这样 ``feature/universal-cli-entry`` 单独检出即可运行，同时对外仍暴露
``start/stop/interrupt/stream_turn/get_state`` 这套稳定接口。
"""
from __future__ import annotations

import asyncio
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import AsyncIterator, Optional

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from autocoder.cli.events import (
    CliEvent, EV_AGENT_MESSAGE, EV_ERROR, EV_MEMORY_UPDATE,
    EV_TOOL_FINISHED, EV_TURN_ABORTED, EV_TURN_COMPLETED, EV_TURN_STARTED,
    TERMINAL_EVENTS,
)
from autocoder.cli.mcp_tools import create_mcp_tools
from autocoder.cli.paths import runtime_root

try:
    from langchain_core.callbacks import BaseCallbackHandler
except Exception:  # pragma: no cover - 老版本 langchain-core 降级
    BaseCallbackHandler = object  # type: ignore[assignment]

from autocoder.context.file_tracker import FileTracker
from autocoder.context.token_tracker import TokenTracker
from autocoder.harness import AuditLogger, PermissionPolicy
from autocoder.memory import (
    MemoryConsolidator, MemoryInjector, MemoryRecorder, MemoryWorkspace,
    create_memory_tools,
)
from autocoder.models.turn import TurnContext, TurnStatus
from autocoder.orchestrator.hook_engine import (
    Condition, HookAction, HookEngine, HookEvent, Rule,
)
from autocoder.rag.retriever import rag_search
from autocoder.skills import init_skills
from autocoder.tasks import (
    EventBus, RegularTask, SessionTaskContext, TaskScheduler, TurnAbortReason,
)
from autocoder.tasks.events import (
    TurnAbortedEvent, TurnCompleteEvent, TurnStartedEvent,
)
from autocoder.utils.config import Config


class _MessageCallback(BaseCallbackHandler):
    """把每次 LLM 输出转成 CLI 事件；仅 architect 角色的文本对外可见。"""

    def __init__(self, role: str, sink) -> None:
        self.role = role
        self._sink = sink

    def on_llm_end(self, response, **kwargs) -> None:  # noqa: D401
        if self.role != "architect":
            return
        try:
            generations = getattr(response, "generations", None)
            if not generations or not generations[0]:
                return
            text = str(getattr(generations[0][0], "text", "") or "").strip()
            if text:
                self._sink(EV_AGENT_MESSAGE, {"role": "architect", "content": text})
        except Exception:
            pass


class CliAgentEngine:
    """CLI 专用引擎：装配 + 结构化事件流 + 状态快照。"""

    def __init__(
        self,
        workspace_dir: Optional[str] = None,
        sandbox: Optional[str] = None,
        verbose: bool = False,
        max_tool_calls: int = 15,
        consolidate_every: int = 3,
        policy_guard=None,
        approval_callback=None,
    ) -> None:
        self.policy_guard = policy_guard
        self.approval_callback = approval_callback
        self.workspace = Path(workspace_dir) if workspace_dir else Config.WORKSPACE_DIR
        self.sandbox = sandbox or os.getenv("AUTOCODER_SANDBOX", "workspace_write")
        self.verbose = verbose
        self.max_tool_calls = max_tool_calls
        self.consolidate_every = consolidate_every

        self.file_tracker = FileTracker()
        self.token_tracker = TokenTracker(
            model_context_window=Config.MODEL_CONTEXT_WINDOW,
            auto_compact_ratio=Config.AUTO_COMPACT_TOKEN_RATIO,
            hard_limit_ratio=Config.HARD_LIMIT_RATIO,
            max_tool_output_tokens=Config.MAX_TOOL_OUTPUT_TOKENS,
        )

        self._event_queue: asyncio.Queue = asyncio.Queue()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stack: Optional[AsyncExitStack] = None
        self._graph = None
        self._event_bus: Optional[EventBus] = None
        self._scheduler: Optional[TaskScheduler] = None
        self._session_ctx: Optional[SessionTaskContext] = None
        self._current_ctx: Optional[TurnContext] = None
        self._current_turn_id = ""
        self._architect_seen = False
        self._started = False

        self.mem_workspace: Optional[MemoryWorkspace] = None
        self.mem_recorder: Optional[MemoryRecorder] = None
        self.mem_consolidator: Optional[MemoryConsolidator] = None
        self.tool_registry = None          # core.ToolRegistry（MCP + 外部 MCP 工具）
        self.schedule = None               # store.schedule.Scheduler（持久化定时任务）
        self._external_mcp: list = []

    # ── 生命周期 ─────────────────────────────────────────────
    async def start(self) -> None:
        if self._started:
            return
        self._loop = asyncio.get_running_loop()
        # 延迟导入装配依赖：--version/--help/--doctor 不需要加载 LangGraph，
        # 也让 CLI 启动路径不被其它会话对状态机的改动牵连。
        from autocoder.agent.state_machine import build_graph

        root = runtime_root()
        load_dotenv(root / ".env")
        Config.apply_proxy()
        init_skills(str(root / "skills"))

        self.workspace.mkdir(parents=True, exist_ok=True)
        os.environ["AUTOCODER_WORKSPACE"] = str(self.workspace)

        server_path = root / "mcp_server" / "mcp_server.py"
        if not server_path.is_file():
            raise FileNotFoundError(f"MCP Server not found: {server_path}")
        params = StdioServerParameters(
            command=sys.executable, args=[str(server_path)], env=os.environ.copy()
        )

        self._stack = AsyncExitStack()
        transport = await self._stack.enter_async_context(stdio_client(params))
        session = await self._stack.enter_async_context(
            ClientSession(transport[0], transport[1])
        )
        await session.initialize()
        mcp_tools = await create_mcp_tools(session)

        # 外部 MCP Server（可选）：<workspace>/.autocoder/mcp.json 或 AUTOCODER_MCP_CONFIG
        try:
            from autocoder.store.mcp_client import (
                MCPClient, MCPToolAdapter, load_mcp_config, to_langchain_tool,
            )
            mcp_cfg = (os.getenv("AUTOCODER_MCP_CONFIG")
                       or str(self.workspace / ".autocoder" / "mcp.json"))
            for cfg in load_mcp_config(mcp_cfg):
                try:
                    client = MCPClient(
                        cfg["command"], cfg["args"], env=cfg.get("env"),
                        name=cfg["name"],
                    )
                    await client.connect()
                    self._external_mcp.append(client)
                    for info in await client.list_tools():
                        adapter = MCPToolAdapter(client, info)
                        mcp_tools.append(to_langchain_tool(adapter))
                except Exception as exc:  # noqa: BLE001
                    print(f"⚠️ 外部 MCP 连接失败（{cfg.get('name')}）: {exc}")
        except Exception:
            pass

        from autocoder.core.adapters import build_registry
        self.tool_registry = build_registry(mcp_tools)

        hook_engine = HookEngine()
        hooks_json = root / "plugins" / "hooks.json"
        if hooks_json.is_file():
            hook_engine.load_from_json(hooks_json)
        try:
            hook_engine.register(Rule(
                name="fallback-block-rm-rf",
                event=HookEvent.PRE_TOOL_USE,
                action=HookAction.WARN,
                matcher="mcp_execute_bash",
                conditions=[Condition(field="command", operator="regex_match",
                                      pattern=r"rm\s+-rf")],
                message="[Fallback] Dangerous 'rm -rf' blocked.",
            ))
        except Exception:
            pass

        audit_logger = AuditLogger(log_dir=self.workspace / ".autocoder" / "audit")
        permission_policy = PermissionPolicy.from_sandbox_mode(self.sandbox)
        from autocoder.core.snapshot import SnapshotStore
        self.snapshot_store = SnapshotStore(self.workspace)
        common = dict(api_key=Config.LLM_API_KEY, base_url=Config.LLM_BASE_URL)

        def _llm(model: str, temperature: float, with_callback: bool) -> ChatOpenAI:
            kwargs = dict(common, model=model, temperature=temperature)
            if with_callback:
                try:
                    return ChatOpenAI(
                        callbacks=[_MessageCallback("architect", self._emit_callback)],
                        **kwargs,
                    )
                except (TypeError, ValueError):
                    pass
            return ChatOpenAI(**kwargs)

        architect_llm = _llm(Config.ARCHITECT_MODEL, 0.1, True)
        coder_llm = _llm(Config.CODER_MODEL, 0.0, False)

        self.mem_workspace = MemoryWorkspace(self.workspace)
        self.mem_workspace.ensure_initialized()
        self.mem_recorder = MemoryRecorder(self.mem_workspace)
        self.mem_consolidator = MemoryConsolidator(self.mem_workspace, architect_llm)
        mem_injector = MemoryInjector(self.mem_workspace)
        mem_tools = create_memory_tools(self.workspace)

        # 原始 build_graph 签名：不传 event_sink / verbose，保持对已提交代码的依赖
        self._graph = build_graph(
            architect_llm=architect_llm,
            coder_llm=coder_llm,
            mcp_tools=mcp_tools,
            hook_engine=hook_engine,
            rag_tool=rag_search,
            memory_tools=mem_tools,
            memory_injector=mem_injector,
            max_tool_calls_per_turn=self.max_tool_calls,
            workspace_dir=str(self.workspace),
            file_tracker=self.file_tracker,
            token_tracker=self.token_tracker,
            audit_logger=audit_logger,
            permission_policy=permission_policy,
            policy_guard=self.policy_guard,
            approval_callback=self.approval_callback,
            snapshot_store=self.snapshot_store,
        )

        self._event_bus = EventBus(handler=self._on_lifecycle_event)
        self._session_ctx = SessionTaskContext(
            graph=self._graph,
            lang_config={"configurable": {"thread_id": "main_session"}},
            event_bus=self._event_bus,
        )
        self._scheduler = TaskScheduler(self._session_ctx)

        # 持久化定时任务（可选）：<workspace>/.autocoder/schedules.json
        try:
            from autocoder.store.schedule import Scheduler
            self.schedule = Scheduler(
                storage_path=self.workspace / ".autocoder" / "schedules.json"
            )
            self.schedule.register_handler("agent_turn", self._scheduled_turn)
            self.schedule.load()
            await self.schedule.start()
        except Exception:
            self.schedule = None
        self._started = True

    async def stop(self) -> None:
        if self.schedule is not None:
            try:
                await self.schedule.stop()
            except Exception:
                pass
            self.schedule = None
        for client in self._external_mcp:
            try:
                await client.close()
            except Exception:
                pass
        self._external_mcp = []
        if self._stack is not None:
            try:
                await self._stack.aclose()
            finally:
                self._stack = None
        self._started = False

    # ── 后台定时任务 ─────────────────────────────────────────
    async def _scheduled_turn(self, prompt: str = "") -> None:
        if not prompt:
            return
        if self._scheduler is not None and self._scheduler._active is not None:
            return  # 有活跃 turn 时跳过本次触发，避免打断用户对话
        async for _ in self.stream_turn(prompt, thread_id="schedule"):
            pass

    def add_schedule(self, spec: str, prompt: str, name: str = "") -> Optional[str]:
        """添加定时任务：按 spec（如 ``@every 30m`` / ``*/5 * * * *``）执行 prompt。"""
        if self.schedule is None:
            return None
        import uuid as _uuid
        name = name or f"turn-{_uuid.uuid4().hex[:6]}"
        self.schedule.register_handler("agent_turn", self._scheduled_turn)
        return self.schedule.every(spec, self._scheduled_turn, name=name,
                                   handler="agent_turn", prompt=prompt)

    def list_schedules(self) -> list:
        return self.schedule.list() if self.schedule is not None else []

    async def interrupt(self) -> None:
        if self._scheduler is not None:
            await self._scheduler.abort_all_tasks(TurnAbortReason.INTERRUPTED)

    # ── 事件通道 ─────────────────────────────────────────────
    def _emit_callback(self, etype: str, payload: dict) -> None:
        """从 LLM callback（可能跨线程）安全地投递事件。"""
        ev = CliEvent.of(etype, self._current_turn_id, **payload)
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self._event_queue.put_nowait, ev)
        except RuntimeError:
            pass

    def _on_lifecycle_event(self, event) -> None:
        if isinstance(event, TurnStartedEvent):
            return  # 由 stream_turn 自己发出，避免重复
        if isinstance(event, TurnCompleteEvent):
            self._emit_callback(EV_TURN_COMPLETED, {
                "summary": event.last_agent_message or "",
                "duration_ms": event.duration_ms,
            })
        elif isinstance(event, TurnAbortedEvent):
            reason = getattr(event.reason, "value", str(event.reason))
            self._emit_callback(EV_TURN_ABORTED, {
                "reason": reason, "duration_ms": event.duration_ms,
            })

    @staticmethod
    def _tool_event(turn_id: str, record, index: int = 0) -> CliEvent:
        return CliEvent.of(
            EV_TOOL_FINISHED, turn_id,
            tool_name=getattr(record, "tool_name", ""),
            success=bool(getattr(record, "success", True)),
            blocked=bool(getattr(record, "blocked", False)),
            args=getattr(record, "tool_args", {}) or {},
            content=str(getattr(record, "content",
                                getattr(record, "output", "")) or "")[:2000],
            index=index,
        )

    # ── 核心：一次对话 → 事件流 ─────────────────────────────
    async def stream_turn(
        self, user_input: str, thread_id: str = "main_session"
    ) -> AsyncIterator[CliEvent]:
        if not self._started:
            raise RuntimeError("CliAgentEngine.start() 尚未调用")

        self._session_ctx.lang_config = {"configurable": {"thread_id": thread_id}}
        while not self._event_queue.empty():
            try:
                self._event_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

        ctx = TurnContext(max_tool_calls=self.max_tool_calls)
        self._current_ctx = ctx
        self._current_turn_id = ctx.turn_id
        self._architect_seen = False
        before_tool_count = len(self.file_tracker._tool_history)
        cursor = before_tool_count

        self._event_queue.put_nowait(
            CliEvent.of(EV_TURN_STARTED, ctx.turn_id, user_input=user_input)
        )
        await self._scheduler.spawn_task(RegularTask(), ctx, user_input)

        end_event: Optional[CliEvent] = None
        while True:
            while cursor < len(self.file_tracker._tool_history):
                record = self.file_tracker._tool_history[cursor]
                cursor += 1
                yield self._tool_event(ctx.turn_id, record, cursor - before_tool_count - 1)

            if ctx.status in (TurnStatus.INTERRUPTED, TurnStatus.ABORTED):
                break
            try:
                ev = await asyncio.wait_for(self._event_queue.get(), timeout=0.15)
            except asyncio.TimeoutError:
                if self._scheduler._active is None and end_event is not None:
                    break
                continue

            if (ev.type == EV_TURN_COMPLETED and not self._architect_seen
                    and str(ev.payload.get("summary") or "").strip()):
                yield CliEvent.of(EV_AGENT_MESSAGE, ctx.turn_id,
                                  role="architect", content=ev.payload["summary"])
                self._architect_seen = True
            if ev.type == EV_AGENT_MESSAGE and ev.payload.get("role") == "architect":
                self._architect_seen = True
            yield ev
            if ev.type in TERMINAL_EVENTS:
                end_event = ev
            if end_event is not None and self._scheduler._active is None:
                break

        while cursor < len(self.file_tracker._tool_history):
            record = self.file_tracker._tool_history[cursor]
            cursor += 1
            yield self._tool_event(ctx.turn_id, record, cursor - before_tool_count - 1)

        active = self._scheduler._active
        if active is not None:
            try:
                await asyncio.wait_for(active.done.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass

        if end_event is None:
            if ctx.status in (TurnStatus.INTERRUPTED, TurnStatus.ABORTED):
                reason = str(ctx.aborted_reason or "")
                if ctx.last_agent_message and not self._architect_seen:
                    yield CliEvent.of(EV_AGENT_MESSAGE, ctx.turn_id,
                                      role="architect", content=ctx.last_agent_message)
                    self._architect_seen = True
                end_event = CliEvent.of(EV_TURN_ABORTED, ctx.turn_id, reason=reason)
            elif ctx.status == TurnStatus.FAILED:
                end_event = CliEvent.of(EV_ERROR, ctx.turn_id,
                                        message=str(ctx.aborted_reason or "turn failed"))
            else:
                summary = ctx.last_agent_message or ""
                if summary and not self._architect_seen:
                    yield CliEvent.of(EV_AGENT_MESSAGE, ctx.turn_id,
                                      role="architect", content=summary)
                    self._architect_seen = True
                end_event = CliEvent.of(EV_TURN_COMPLETED, ctx.turn_id,
                                        summary=summary, duration_ms=ctx.duration_ms)
            yield end_event

        # 记忆记录 + 定期整合
        if ctx.status == TurnStatus.COMPLETED:
            new_tools = [
                {"tool_name": r.tool_name, "tool_args": {}, "success": r.success}
                for r in self.file_tracker._tool_history[before_tool_count:]
            ]
            self.mem_recorder.record_turn(
                user_input=user_input,
                architect_response=ctx.last_agent_message or "",
                tool_calls=new_tools,
            )
            if (self.mem_recorder.turn_count > 0
                    and self.mem_recorder.turn_count % self.consolidate_every == 0):
                try:
                    await self.mem_consolidator.consolidate()
                    yield CliEvent.of(
                        EV_MEMORY_UPDATE, ctx.turn_id,
                        message=f"第 {self.mem_recorder.turn_count} turn 记忆整合完成",
                    )
                except Exception:
                    pass

        self._current_ctx = None
        self._current_turn_id = ""

    # ── 状态快照 ─────────────────────────────────────────────
    def get_state(self) -> dict:
        ctx = self._current_ctx
        return {
            "phase": ctx.phase.value if ctx else "idle",
            "status": ctx.status.value if ctx else "idle",
            "turn_id": ctx.turn_id if ctx else "",
            "tool_calls": ctx.tool_calls if ctx else 0,
            "max_tool_calls": self.max_tool_calls,
            "context": self.file_tracker.get_stats(),
            "token": {
                "cum_input": self.token_tracker.cumulative_input_tokens,
                "cum_output": self.token_tracker.cumulative_output_tokens,
                "api_calls": self.token_tracker.total_api_calls,
                "window": Config.MODEL_CONTEXT_WINDOW,
            },
            "workspace": str(self.workspace),
            "sandbox": self.sandbox,
            "architect_model": Config.ARCHITECT_MODEL,
            "coder_model": Config.CODER_MODEL,
        }


__all__ = ["CliAgentEngine"]
