"""
CLI 侧的应用适配层。

本层复用 ``autocoder.cli.engine.CliAgentEngine`` —— CLI 分支**自包含**的装配
（MCP / LLM / Graph / Harness / Memory + 结构化事件流，只依赖仓库已提交模块，
不引用其它分支的运行时代码）。
在此之上补齐「入口」专属能力：

- 启动配置覆盖（模型 / 工作区 / 沙箱 / 工具预算），且工作区默认锚定项目根，
  不再依赖进程 CWD —— 这是「在任意目录、任意终端唤起」的前提
- 会话持久化与 ``--continue`` / ``--resume`` / ``--session-id``
- ``--append-system-prompt`` 会话级约束注入
- 一次 Turn → ``TurnResult``（供 text / json / stream-json 三种输出复用）
- slash 命令所需的状态快照：status / doctor / usage / memory / sessions
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from langchain_core.messages import HumanMessage

from autocoder.cli import __version__
from autocoder.cli.args import Options
from autocoder.cli.console import Console, TerminalCapabilities
from autocoder.cli.paths import resolve_workspace, runtime_root
from autocoder.cli.sessions import SessionStore, SessionRecord, normalize_session_id
from autocoder.cli.events import (
    EV_AGENT_MESSAGE, EV_ERROR, EV_TOOL_FINISHED, EV_TURN_ABORTED,
    EV_TURN_COMPLETED, EV_TURN_STARTED,
)


@dataclass
class TurnResult:
    """一次 Turn 的规范化结果，三种输出格式共用。"""

    prompt: str
    message: str = ""
    status: str = "completed"           # completed | failed | aborted | interrupted
    turn_id: str = ""
    duration_ms: int = 0
    tool_calls: list[dict] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    error: Optional[str] = None
    limit_exceeded: bool = False       # 工具调用预算耗尽 → 退出码 53

    @property
    def ok(self) -> bool:
        return self.status == "completed" and self.error is None


class AutoCoderApp:
    """CLI ↔ CliAgentEngine 适配门面。"""

    def __init__(
        self,
        options: Options,
        console: Console,
        caps: TerminalCapabilities,
        policy_guard=None,
        approval_callback=None,
    ) -> None:
        self.options = options
        self.console = console
        self.caps = caps
        self.policy_guard = policy_guard
        self.approval_callback = approval_callback

        self.engine: Any = None
        self.workspace: Optional[Path] = None
        self.thread_id = normalize_session_id(options.session_id or "main_session")

        self.session_store = SessionStore(enabled=not options.no_session_persistence)
        self.session_record: Optional[SessionRecord] = None
        self._recap: Optional[str] = None
        self._first_turn = True
        self._history: list[str] = []

    # ── 生命周期 ─────────────────────────────────────────────
    async def __aenter__(self) -> "AutoCoderApp":
        await self.start()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        await self.stop()
        return False

    async def start(self) -> None:
        self._apply_overrides()

        from autocoder.cli.engine import CliAgentEngine

        self.engine = CliAgentEngine(
            workspace_dir=str(self.workspace),
            sandbox=self.options.sandbox or os.getenv("AUTOCODER_SANDBOX", "workspace_write"),
            verbose=(not self.options.is_headless) or self.options.verbose,
            max_tool_calls=self.options.max_tool_calls or 15,
            policy_guard=self.policy_guard,
            approval_callback=self.approval_callback,
        )
        await self.engine.start()
        self._restore_session()

    async def stop(self) -> None:
        if self.engine is not None:
            try:
                await self.engine.stop()
            except Exception:
                pass

    async def abort(self) -> None:
        if self.engine is not None:
            await self.engine.interrupt()

    # ── 启动配置 ─────────────────────────────────────────────
    def _apply_overrides(self) -> None:
        """把 CLI 参数覆盖到 Config；同时修正「workspace 依赖 CWD」的历史问题。"""
        from autocoder.utils.config import Config

        self.workspace = resolve_workspace(self.options.workspace)
        Config.WORKSPACE_DIR = self.workspace
        os.environ["AUTOCODER_WORKSPACE"] = str(self.workspace)

        if self.options.model:
            Config.ARCHITECT_MODEL = self.options.model
            Config.CODER_MODEL = self.options.model
        if self.options.architect_model:
            Config.ARCHITECT_MODEL = self.options.architect_model
        if self.options.coder_model:
            Config.CODER_MODEL = self.options.coder_model
        if self.options.sandbox:
            os.environ["AUTOCODER_SANDBOX"] = self.options.sandbox

    # ── 会话 ─────────────────────────────────────────────────
    def _restore_session(self) -> None:
        from autocoder.utils.config import Config

        assert self.workspace is not None
        session: Optional[SessionRecord] = None
        if self.options.resume:
            session = self.session_store.get(self.workspace, self.options.resume)
            if session is None:
                self.console.warn(f"找不到会话 {self.options.resume!r}，将创建新会话", stream="stderr")
        elif self.options.continue_session:
            session = self.session_store.latest(self.workspace)
        elif self.options.session_id:
            session = self.session_store.get(self.workspace, self.options.session_id)

        if session is None:
            session = self.session_store.create(
                self.workspace,
                model=Config.ARCHITECT_MODEL,
                session_id=self.options.session_id,
            )
        else:
            self._recap = SessionStore.build_recap(session)
            self.thread_id = normalize_session_id(session.id)
            self.session_store.save(self.workspace, session)

        self.session_record = session

    def _inject_session_context(self) -> None:
        """把恢复摘要 / 追加指令作为 SystemRuntime 消息注入首轮。"""
        if self.engine is None or not self._first_turn:
            return
        self._first_turn = False

        blocks: list[str] = []
        if self._recap:
            blocks.append(self._recap)
            self._recap = None
        if self.options.append_system_prompt:
            blocks.append(
                "[ADDITIONAL INSTRUCTIONS] Apply the following constraints to this session:\n"
                + self.options.append_system_prompt
            )
        for block in blocks:
            try:
                self.engine._session_ctx.injected_messages.append(
                    HumanMessage(content=block, name="SystemRuntime")
                )
            except Exception:
                pass

    # ── 核心：一次 Turn ──────────────────────────────────────
    async def run_turn(
        self,
        prompt: str,
        on_event: Optional[Callable[[Any], None]] = None,
    ) -> TurnResult:
        started = time.time()
        self._inject_session_context()
        self._history.append(prompt)

        result = TurnResult(prompt=prompt)
        last_architect = ""
        completion_summary = ""
        tool_calls: list[dict] = []
        user_logged = False
        assistant_logged = False

        def _persist(role: str, content: str = "", **kw) -> None:
            """把一条消息追加到会话日志并立即落盘（每条对话都保存）。"""
            if (self.session_record is None
                    or self.options.no_session_persistence
                    or not self.session_store.enabled):
                return
            try:
                self.session_store.append_message(
                    self.workspace, self.session_record, role, content,
                    turn_id=kw.pop("turn_id", result.turn_id), **kw,
                )
            except Exception:
                pass

        def _log_user() -> None:
            nonlocal user_logged
            if not user_logged:
                _persist("user", prompt, ts=started, turn_id=result.turn_id)
                user_logged = True

        try:
            async for event in self.engine.stream_turn(prompt, thread_id=self.thread_id):
                if on_event is not None:
                    try:
                        on_event(event)
                    except Exception:
                        pass

                result.turn_id = getattr(event, "turn_id", "") or result.turn_id
                payload = getattr(event, "payload", {}) or {}
                etype = getattr(event, "type", "")
                _log_user()

                if etype == EV_AGENT_MESSAGE:
                    role = str(payload.get("role") or "architect")
                    content = str(payload.get("content") or "").strip()
                    if role == "architect" and content:
                        last_architect = content
                    if role == "system":
                        text = str(payload.get("content") or "")
                        if "预算耗尽" in text or "budget" in text.lower():
                            result.limit_exceeded = True
                    if content:
                        _persist(role, content)
                        if role in ("architect", "coder", "coder_report"):
                            assistant_logged = True
                elif etype == EV_TOOL_FINISHED:
                    tool_calls.append({
                        "tool_name": payload.get("tool_name", ""),
                        "success": bool(payload.get("success", True)),
                        "blocked": bool(payload.get("blocked", False)),
                    })
                    _persist(
                        "tool",
                        str(payload.get("content") or ""),
                        name=str(payload.get("tool_name") or ""),
                        args=payload.get("args") if isinstance(payload.get("args"), dict) else {},
                        success=bool(payload.get("success", True)),
                        blocked=bool(payload.get("blocked", False)),
                        duration_ms=float(payload.get("duration_ms") or 0.0),
                        error=str(payload.get("error") or ""),
                    )
                elif etype == EV_TURN_COMPLETED:
                    result.status = "completed"
                    completion_summary = str(payload.get("summary") or "")
                elif etype == EV_TURN_ABORTED:
                    result.status = "interrupted"
                    result.error = str(payload.get("reason") or "interrupted")
                    _persist("system", f"已中断：{result.error}")
                elif etype == EV_ERROR:
                    result.status = "failed"
                    result.error = str(payload.get("message") or "unknown error")
                    _persist("system", f"错误：{result.error}")
        except KeyboardInterrupt:
            await self.abort()
            result.status = "interrupted"
            result.error = "interrupted by user"
        except Exception as exc:
            result.status = "failed"
            result.error = f"{type(exc).__name__}: {exc}"
            _persist("system", f"错误：{result.error}")

        _log_user()

        # graph 的 turn_completed 事件会截断 summary，优先取完整的 architect 消息
        result.message = last_architect or completion_summary or ""
        if result.message and not assistant_logged:
            _persist("architect", result.message)
        result.tool_calls = tool_calls
        result.duration_ms = int((time.time() - started) * 1000)
        try:
            result.usage = self.engine.get_state().get("token", {}) or {}
        except Exception:
            result.usage = {}

        if self.session_record and not self.options.no_session_persistence:
            self.session_store.append_turn(
                self.workspace, self.session_record, prompt, result.message
            )
        return result

    # ── 交互命令所需能力 ─────────────────────────────────────
    @property
    def history(self) -> list[str]:
        return list(self._history)

    def session_messages(self) -> list[dict]:
        """当前会话的全部消息（按时间顺序，供 Web / 导出消费）。"""
        if self.session_record is None:
            return []
        return [m.to_dict() for m in self.session_record.messages]

    def status(self) -> dict:
        from autocoder.utils.config import Config

        state = {}
        try:
            state = self.engine.get_state() if self.engine else {}
        except Exception:
            pass
        return {
            "version": __version__,
            "mode": self.options.mode,
            "architect_model": state.get("architect_model", Config.ARCHITECT_MODEL),
            "coder_model": state.get("coder_model", Config.CODER_MODEL),
            "workspace": str(self.workspace or state.get("workspace", "")),
            "sandbox": state.get("sandbox", self.options.sandbox or "workspace_write"),
            "session_id": self.session_record.id if self.session_record else "-",
            "thread_id": self.thread_id,
            "turns_this_process": len(self._history),
            "session_turns": len(self.session_record.turns) if self.session_record else 0,
            "max_tool_calls": self.options.max_tool_calls or 15,
        }

    def usage(self) -> dict:
        try:
            return self.engine.get_state().get("token", {}) or {}
        except Exception:
            return {}

    def memory_summary(self) -> str:
        try:
            return (self.engine.mem_workspace.read_file("memory_summary.md") or "").strip()
        except Exception:
            return ""

    async def consolidate_memory(self) -> bool:
        try:
            await self.engine.mem_consolidator.consolidate()
            return True
        except Exception as exc:
            self.console.warn(f"[Memory] 整合失败: {exc}")
            return False

    def reset_conversation(self) -> None:
        """新建 LangGraph thread → 干净上下文，无需重启 MCP/LLM。"""
        self.thread_id = "turn-" + uuid.uuid4().hex[:10]
        self._history.clear()
        try:
            self.engine.file_tracker._files.clear()
            self.engine.file_tracker._tool_history.clear()
            self.engine.file_tracker._dir_listings.clear()
            self.engine._session_ctx.injected_messages.clear()
        except Exception:
            pass
        self.session_record = self.session_store.create(
            self.workspace,
            model=self.status().get("architect_model", ""),
        )
        self.thread_id = normalize_session_id(self.session_record.id)
        self._recap = None
        self._first_turn = True

    async def _restart_engine(self) -> None:
        """重启引擎（LLM / MCP Server 绑定在启动时，热切换需要重建）。"""
        await self.engine.stop()
        from autocoder.cli.engine import CliAgentEngine
        self.engine = CliAgentEngine(
            workspace_dir=str(self.workspace),
            sandbox=self.options.sandbox or os.getenv("AUTOCODER_SANDBOX", "workspace_write"),
            verbose=(not self.options.is_headless) or self.options.verbose,
            max_tool_calls=self.options.max_tool_calls or 15,
            policy_guard=self.policy_guard,
            approval_callback=self.approval_callback,
        )
        await self.engine.start()
        self.thread_id = "turn-" + uuid.uuid4().hex[:10]

    async def set_model(self, model: Optional[str] = None,
                        architect: Optional[str] = None,
                        coder: Optional[str] = None) -> tuple[bool, str]:
        from autocoder.utils.config import Config

        if model:
            architect = coder = model
        if architect:
            Config.ARCHITECT_MODEL = architect
        if coder:
            Config.CODER_MODEL = coder
        try:
            await self._restart_engine()
            return True, f"模型已切换：Architect={Config.ARCHITECT_MODEL}, Coder={Config.CODER_MODEL}"
        except Exception as exc:
            return False, f"切换失败（{exc}）；可改用 --model 重新启动"

    async def set_sandbox(self, mode: str) -> tuple[bool, str]:
        if mode not in ("read_only", "workspace_write", "full_access"):
            return False, "可选值：read_only / workspace_write / full_access"
        self.options.sandbox = mode
        os.environ["AUTOCODER_SANDBOX"] = mode
        try:
            await self._restart_engine()
            return True, f"沙箱已切换为 {mode}"
        except Exception as exc:
            return False, f"切换失败（{exc}）；可改用 --sandbox 重新启动"

    async def set_workspace(self, path: str) -> tuple[bool, str]:
        from autocoder.utils.config import Config

        target = Path(path).expanduser().resolve()
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return False, f"工作区不可创建：{exc}"
        self.workspace = target
        Config.WORKSPACE_DIR = target
        os.environ["AUTOCODER_WORKSPACE"] = str(target)
        try:
            await self._restart_engine()
        except Exception as exc:
            return False, f"切换失败（{exc}）；可改用 --workspace 重新启动"
        self.session_record = self.session_store.create(
            target, model=Config.ARCHITECT_MODEL
        )
        self.thread_id = normalize_session_id(self.session_record.id)
        self._first_turn = True
        return True, f"工作区已切换为 {target}"

    def list_sessions(self) -> list[SessionRecord]:
        return self.session_store.list(self.workspace) if self.workspace else []

    # ── 自检 ─────────────────────────────────────────────────
    def doctor_report(self) -> list[tuple[str, bool, str]]:
        from autocoder.utils.config import Config

        root = runtime_root()
        checks: list[tuple[str, bool, str]] = []

        def add(label: str, ok: bool, detail: str = "") -> None:
            checks.append((label, bool(ok), detail))

        add("版本", True, f"AutoCoder {__version__}")
        add("终端能力", True, self.caps.describe())
        add("运行时根目录", root.is_dir(), str(root))
        add("MCP Server", (root / "mcp_server" / "mcp_server.py").is_file(),
            str(root / "mcp_server" / "mcp_server.py"))
        add("安全规则", (root / "plugins" / "hooks.json").is_file(),
            str(root / "plugins" / "hooks.json"))
        try:
            assert self.workspace is not None
            self.workspace.mkdir(parents=True, exist_ok=True)
            writable = os.access(self.workspace, os.W_OK)
        except OSError:
            writable = False
        add("工作区可写", writable, str(self.workspace))
        add("LLM Base URL", bool(Config.LLM_BASE_URL), Config.LLM_BASE_URL)
        add("LLM API Key", bool(Config.LLM_API_KEY),
            "已配置" if Config.LLM_API_KEY else "未配置（本地 Ollama 可忽略）")
        add("Architect 模型", bool(Config.ARCHITECT_MODEL), Config.ARCHITECT_MODEL)
        add("Coder 模型", bool(Config.CODER_MODEL), Config.CODER_MODEL)

        optional = ["rich", "prompt_toolkit", "tiktoken"]
        if sys.platform == "win32":
            optional.append("colorama")
        for dep in optional:
            try:
                __import__(dep)
                add(f"可选依赖 {dep}", True, "已安装")
            except Exception:
                add(f"可选依赖 {dep}", False, "未安装（自动降级，不影响运行）")

        add("会话目录", self.session_store.enabled, str(self.session_store.base))
        return checks


def make_cli_approval_callback(console: Console, options: Options):
    """构造 CLI 审批回调：交互终端询问 y/N，非交互环境 fail-closed。"""
    async def _approve(req) -> bool:
        console.warn(
            f"[审批] 工具 {req.tool_name} 请求执行（规则 {req.rule}）：{req.reason}",
            stream="stderr",
        )
        console.warn(f"[审批] 参数：{req.args}", stream="stderr")
        if options.is_headless or not getattr(console.caps, "stdin_is_tty", False):
            console.warn("[审批] 非交互环境无审批通道，已拒绝（fail-closed）", stream="stderr")
            return False
        try:
            answer = await asyncio.to_thread(input, "允许执行？[y/N] ")
        except (EOFError, KeyboardInterrupt):
            return False
        return answer.strip().lower() in ("y", "yes", "是")
    return _approve


__all__ = ["AutoCoderApp", "TurnResult", "make_cli_approval_callback"]
