"""通用 Agent 运行时 —— 入口通用能力核心。

职责：
- 装配 MCP / LLM / Graph / Memory / Harness（与 UI 无关）
- 提供 stream_turn()：把一次对话转化为结构化事件流（SSE 可直接消费）
- 提供 interrupt() / get_state() / 会话管理

CLI（main.py）与 Web（client/server）都复用这里，不再各写一份装配。
"""
from __future__ import annotations

import asyncio
import os
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import AsyncIterator, Optional

from dotenv import load_dotenv

_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(_ROOT / ".env")

from langchain_openai import ChatOpenAI
from mcp.client.stdio import stdio_client, StdioServerParameters
from mcp.client.session import ClientSession

from autocoder.utils.config import Config
from autocoder.agent.state_machine import build_graph
from autocoder.skills import init_skills
from autocoder.rag.retriever import rag_search
from autocoder.orchestrator.hook_engine import (
    HookEngine, HookEvent, Rule, Condition, HookAction,
)
from autocoder.context.file_tracker import FileTracker
from autocoder.context.token_tracker import TokenTracker
from autocoder.harness import AuditLogger, PermissionPolicy
from autocoder.memory import (
    MemoryWorkspace, MemoryRecorder, MemoryConsolidator,
    MemoryInjector, create_memory_tools,
)
from autocoder.models.turn import TurnContext, TurnStatus
from autocoder.runtime.events import AgentEvent, EventType
from autocoder.runtime.mcp_tools import create_mcp_tools
from autocoder.tasks import (
    TaskScheduler, SessionTaskContext, RegularTask, EventBus, TurnAbortReason,
)


class AgentEngine:
    """与 UI 无关的 Agent 运行时。一个进程通常一个实例。"""

    def __init__(
        self,
        workspace_dir: Optional[str] = None,
        sandbox: Optional[str] = None,
        verbose: bool = False,
        max_tool_calls: int = 15,
        consolidate_every: int = 3,
    ):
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
        self._stack: Optional[AsyncExitStack] = None
        self._graph = None
        self._scheduler: Optional[TaskScheduler] = None
        self._session_ctx = None
        self._current_ctx: Optional[TurnContext] = None
        self._started = False

        self.mem_workspace: Optional[MemoryWorkspace] = None
        self.mem_recorder: Optional[MemoryRecorder] = None
        self.mem_consolidator: Optional[MemoryConsolidator] = None
        self.tool_registry = None

    # ── 生命周期 ──────────────────────────────────────────
    async def start(self) -> None:
        if self._started:
            return
        Config.apply_proxy()
        init_skills(str(_ROOT / "skills"))

        self.workspace.mkdir(parents=True, exist_ok=True)
        os.environ["AUTOCODER_WORKSPACE"] = str(self.workspace)

        server_path = _ROOT / "mcp_server" / "mcp_server.py"
        server_params = StdioServerParameters(
            command=sys.executable,
            args=[str(server_path)],
            env=os.environ.copy(),
        )

        self._stack = AsyncExitStack()
        transport = await self._stack.enter_async_context(stdio_client(server_params))
        session = await self._stack.enter_async_context(
            ClientSession(transport[0], transport[1])
        )
        await session.initialize()
        mcp_tools = await create_mcp_tools(session)
        from autocoder.core.adapters import build_registry
        self.tool_registry = build_registry(mcp_tools)

        hook_engine = HookEngine()
        hook_engine.load_from_json(_ROOT / "plugins" / "hooks.json")
        hook_engine.register(Rule(
            name="fallback-block-rm-rf",
            event=HookEvent.PRE_TOOL_USE,
            action=HookAction.WARN,
            matcher="mcp_execute_bash",
            conditions=[Condition(field="command", operator="regex_match", pattern=r"rm\s+-rf")],
            message="[Fallback] Dangerous 'rm -rf' blocked.",
        ))

        audit_logger = AuditLogger(log_dir=self.workspace / ".autocoder" / "audit")
        permission_policy = PermissionPolicy.from_sandbox_mode(self.sandbox)
        from autocoder.core.snapshot import SnapshotStore
        self.snapshot_store = SnapshotStore(self.workspace)

        architect_llm = ChatOpenAI(
            model=Config.ARCHITECT_MODEL, api_key=Config.LLM_API_KEY,
            base_url=Config.LLM_BASE_URL, temperature=0.1,
        )
        coder_llm = ChatOpenAI(
            model=Config.CODER_MODEL, api_key=Config.LLM_API_KEY,
            base_url=Config.LLM_BASE_URL, temperature=0.0,
        )

        self.mem_workspace = MemoryWorkspace(self.workspace)
        self.mem_workspace.ensure_initialized()
        self.mem_recorder = MemoryRecorder(self.mem_workspace)
        self.mem_consolidator = MemoryConsolidator(self.mem_workspace, architect_llm)
        mem_injector = MemoryInjector(self.mem_workspace)
        mem_tools = create_memory_tools(self.workspace)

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
            event_sink=self._sink,
            verbose=self.verbose,
            snapshot_store=self.snapshot_store,
        )

        lang_config = {"configurable": {"thread_id": "main_session"}}
        event_bus = EventBus()
        self._session_ctx = SessionTaskContext(
            graph=self._graph, lang_config=lang_config, event_bus=event_bus
        )
        self._scheduler = TaskScheduler(self._session_ctx)
        self._started = True

    async def stop(self) -> None:
        if self._stack is not None:
            await self._stack.aclose()
            self._stack = None
        self._started = False

    # ── 事件通道 ──────────────────────────────────────────
    def _sink(self, event: AgentEvent) -> None:
        self._event_queue.put_nowait(event)

    # ── 核心：一次对话 → 事件流 ───────────────────────────
    async def stream_turn(self, user_input: str, thread_id: str = "main_session") -> AsyncIterator[AgentEvent]:
        if not self._started:
            raise RuntimeError("AgentEngine.start() 尚未调用")

        # 每个会话独立的 LangGraph thread（checkpointer 按 thread_id 隔离历史）
        self._session_ctx.lang_config = {"configurable": {"thread_id": thread_id}}

        # 清空残留事件
        while not self._event_queue.empty():
            try:
                self._event_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

        ctx = TurnContext(max_tool_calls=self.max_tool_calls)
        self._current_ctx = ctx
        before_tool_count = len(self.file_tracker._tool_history)

        await self._event_queue.put(AgentEvent.turn_started(ctx.turn_id, user_input))
        await self._scheduler.spawn_task(RegularTask(), ctx, user_input)

        end_event: Optional[AgentEvent] = None
        while True:
            if ctx.status in (TurnStatus.INTERRUPTED, TurnStatus.ABORTED):
                break
            try:
                ev = await asyncio.wait_for(self._event_queue.get(), timeout=0.3)
            except asyncio.TimeoutError:
                if self._scheduler._active is None and end_event is not None:
                    break
                continue

            yield ev
            if ev.type in (
                EventType.TURN_COMPLETED.value,
                EventType.TURN_ABORTED.value,
                EventType.ERROR.value,
            ):
                end_event = ev
            if end_event is not None and self._scheduler._active is None:
                break

        # 确保任务句柄收尾
        active = self._scheduler._active
        if active is not None:
            try:
                await asyncio.wait_for(active.done.wait(), timeout=5)
            except asyncio.TimeoutError:
                pass

        if end_event is None:
            if ctx.status in (TurnStatus.INTERRUPTED, TurnStatus.ABORTED):
                end_event = AgentEvent.turn_aborted(ctx.turn_id, ctx.aborted_reason or "")
            else:
                end_event = AgentEvent.turn_completed(ctx.turn_id, summary=ctx.last_agent_message or "")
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
                    await self._event_queue.put(AgentEvent.memory_update(
                        ctx.turn_id, f"第 {self.mem_recorder.turn_count} turn 记忆整合完成"
                    ))
                except Exception:
                    pass

        self._current_ctx = None

    async def interrupt(self) -> None:
        if self._scheduler is not None:
            await self._scheduler.abort_all_tasks(TurnAbortReason.INTERRUPTED)

    # ── 状态快照（供 UI 轮询 / 首屏）─────────────────────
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
