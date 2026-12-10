"""
交互式 REPL。

对齐 Claude Code 的交互语义：
- Turn 运行中继续接收输入，普通输入 / 非即时命令进入待处理队列（steering）
- ``/status`` ``/help`` ``/cost`` 等只读命令在 Turn 运行中立即执行
- ``/`` 单独输入列出命令；``exit`` / ``/exit`` / EOF 退出
- Ctrl+C：有活跃 Turn 时中断该轮，空闲时仅取消当前输入
"""
from __future__ import annotations

import asyncio
from typing import Optional

from autocoder.cli.app import AutoCoderApp
from autocoder.cli.args import Options
from autocoder.cli.commands import CommandContext, build_registry
from autocoder.cli.console import Console
from autocoder.cli.input import InputInterrupted, InputReader


class InteractiveSession:
    def __init__(
        self,
        app: AutoCoderApp,
        console: Console,
        reader: InputReader,
        options: Options,
    ) -> None:
        self.app = app
        self.console = console
        self.reader = reader
        self.options = options
        self.registry = build_registry()
        self.cmd_ctx = CommandContext(app, console, options, self.registry)
        self._pending: list[str] = []
        self._active: Optional[asyncio.Task] = None

    async def run(self) -> int:
        c = self.console
        status = self.app.status()

        with c.sanitize_stdout():
            c.banner(
                "AutoCoder · Interactive",
                f"v{status['version']}  |  workspace: {status['workspace']}",
            )
            c.key_value("architect", status["architect_model"])
            c.key_value("coder", status["coder_model"])
            c.key_value("sandbox", status["sandbox"])
            c.key_value("session", status["session_id"])
            c.key_value("terminal", f"{c.caps.platform} tty={c.caps.is_tty} "
                                    f"color={c.caps.supports_color} emoji={c.caps.supports_emoji}")
            c.dim("输入 /help 查看命令 · exit 退出 · 行尾 \\ 可续行 · Ctrl+C 中断当前轮次")
            c.line()

            if self.options.initial_prompt:
                self._pending.append(self.options.initial_prompt)

            while True:
                # 1) 收集已完成的 Turn
                if self._active is not None and self._active.done():
                    try:
                        self._active.result()
                    except asyncio.CancelledError:
                        pass
                    except Exception as exc:
                        c.error(f"❌ Turn 执行失败: {exc}")
                    self._active = None

                # 2) 优先消化排队输入
                if self._active is None and self._pending:
                    queued = self._pending.pop(0)
                    self._active = asyncio.create_task(self.app.run_turn(queued))
                    continue

                # 3) 读取用户输入（Turn 运行中也能读，实现 steering）
                try:
                    text = await self.reader.read("You: ")
                except InputInterrupted:
                    if self._active is not None and not self._active.done():
                        await self.app.abort()
                        c.warn("🟠 已中断当前轮次", stream="stdout")
                    else:
                        c.dim("输入已取消")
                    continue
                except KeyboardInterrupt:
                    if self._active is not None and not self._active.done():
                        await self.app.abort()
                        c.warn("🟠 已中断当前轮次", stream="stdout")
                    continue

                if text is None:
                    c.line("\n👋 EOF detected. Goodbye!")
                    break

                text = text.strip()
                if not text:
                    continue
                if text.lower() in ("exit", "quit", "q"):
                    c.line("👋 Goodbye!")
                    break

                # 4) Slash 命令
                if text.startswith("/"):
                    parsed = self.registry.resolve(text)
                    is_immediate = parsed is not None and parsed[0].immediate
                    if self._active is not None and not self._active.done() and not is_immediate:
                        self._pending.append(text)
                        c.info("📨 Turn 进行中，命令已加入待处理队列")
                        continue

                    outcome = await self.registry.execute(text, self.cmd_ctx)
                    if outcome.message:
                        c.line(outcome.message)
                    if outcome.action == "exit":
                        break
                    if outcome.action == "clear":
                        self._pending.clear()
                    continue

                # 5) 普通对话
                if self._active is not None and not self._active.done():
                    self._pending.append(text)
                    c.info("📨 Turn 进行中，已加入待处理队列")
                    continue
                self._active = asyncio.create_task(self.app.run_turn(text))

        # 收尾：中断仍在运行的 Turn
        if self._active is not None and not self._active.done():
            await self.app.abort()
            try:
                await self._active
            except (asyncio.CancelledError, Exception):
                pass
        return 0


__all__ = ["InteractiveSession"]
