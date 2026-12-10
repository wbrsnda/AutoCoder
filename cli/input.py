"""
多终端输入读取器。

策略（越靠前越保守）：
1. 传统 cmd.exe / 非 TTY / ``--simple-input`` / ``TERM=dumb`` → 最朴素的 ``input()``
   这是「在 cmd 中也能唤起交互」的兜底路径，不依赖任何终端控制序列。
2. 能力完备的 TTY 且安装了 ``prompt_toolkit`` → 带历史记录、可编辑行、
   Ctrl+C/Ctrl+D 语义的增强输入。
3. 任何增强路径出错都自动回退到 ``input()``，绝不把终端搞崩。

所有路径统一支持：行尾 ``\\`` 续行（粘贴多行代码/日志）、EOF、Ctrl+C。
"""
from __future__ import annotations

import asyncio
from typing import Optional

from autocoder.cli.args import Options
from autocoder.cli.console import Console, TerminalCapabilities
from autocoder.cli.paths import history_file

CTRL_C = "\x03"  # 用户输入被 Ctrl+C 取消的哨兵


class InputInterrupted(Exception):
    """Ctrl+C 取消当前输入（不应导致退出）。"""


class InputReader:
    def __init__(self, console: Console, caps: TerminalCapabilities, options: Options) -> None:
        self.console = console
        self.caps = caps
        self.options = options
        self._session = None
        self._force_plain = (
            options.simple_input
            or not caps.stdin_is_tty
            or not caps.is_tty
            or caps.legacy_console
            or caps.term.lower() == "dumb"
        )

    # ── 增强输入（prompt_toolkit，可选依赖）──────────────────
    def _ensure_session(self):
        if self._session is not None:
            return self._session
        from prompt_toolkit import PromptSession
        from prompt_toolkit.history import FileHistory

        try:
            path = history_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            history = FileHistory(str(path))
        except OSError:
            history = None
        self._session = PromptSession(history=history) if history else PromptSession()
        return self._session

    # ── 朴素输入（cmd.exe / 管道 / 降级）─────────────────────
    def _plain_read_one(self, prompt: str) -> Optional[str]:
        self.console.prompt(prompt)
        try:
            return input()
        except EOFError:
            return None

    async def _read_one(self, prompt: str) -> Optional[str]:
        if self._force_plain:
            try:
                return await asyncio.to_thread(self._plain_read_one, prompt)
            except KeyboardInterrupt:
                return CTRL_C

        try:
            session = self._ensure_session()
            return await session.prompt_async(prompt)
        except EOFError:
            return None
        except KeyboardInterrupt:
            return CTRL_C
        except Exception:
            # 增强输入在个别终端上不可用时，永久降级，避免反复报错
            self._force_plain = True
            try:
                return await asyncio.to_thread(self._plain_read_one, prompt)
            except KeyboardInterrupt:
                return CTRL_C

    # ── 对外：读取一条（支持续行）───────────────────────────
    async def read(self, prompt: str = "> ") -> Optional[str]:
        lines: list[str] = []
        first = True
        while True:
            line = await self._read_one(prompt if first else "... ")
            if line == CTRL_C:
                raise InputInterrupted()
            if line is None:
                return "\n".join(lines) if lines else None
            if line.rstrip().endswith("\\"):
                lines.append(line.rstrip()[:-1])
                first = False
                continue
            lines.append(line)
            return "\n".join(lines)


__all__ = ["InputReader", "InputInterrupted", "CTRL_C"]
