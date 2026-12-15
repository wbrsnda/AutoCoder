"""
交互 REPL 内的 Slash 命令体系。

对齐 Claude Code / Gemini CLI 的习惯：命令只在消息开头识别；名称后的文本作为参数；
``/`` 单独输入列出全部命令；``/status`` ``/help`` ``/cost`` 等只读命令可在
Turn 进行中立即执行（其余命令排队到当前轮次结束后执行）。
"""
from __future__ import annotations

import difflib
import inspect
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional, Union

from autocoder.cli import __version__
from autocoder.cli.app import AutoCoderApp
from autocoder.cli.args import Options
from autocoder.cli.console import Console

Handler = Callable[[str, "CommandContext"], Union["CommandResult", Awaitable["CommandResult"]]]


@dataclass
class CommandResult:
    handled: bool = True
    action: str = "continue"        # continue | exit | clear
    message: str = ""
    immediate: bool = False         # 是否允许在 Turn 进行中立即执行


@dataclass
class CommandContext:
    app: AutoCoderApp
    console: Console
    options: Options
    registry: Optional["CommandRegistry"] = None


@dataclass
class Command:
    name: str
    description: str
    handler: Handler
    usage: str = ""
    aliases: tuple[str, ...] = ()
    immediate: bool = False


class CommandRegistry:
    def __init__(self) -> None:
        self._commands: dict[str, Command] = {}

    def register(self, command: Command) -> None:
        self._commands[command.name] = command
        for alias in command.aliases:
            self._commands.setdefault(alias, command)

    @property
    def commands(self) -> list[Command]:
        seen: set[str] = set()
        unique: list[Command] = []
        for cmd in self._commands.values():
            if cmd.name not in seen:
                seen.add(cmd.name)
                unique.append(cmd)
        return sorted(unique, key=lambda c: c.name)

    def names(self) -> list[str]:
        return [c.name for c in self.commands]

    def resolve(self, text: str) -> Optional[tuple[Command, str]]:
        stripped = text.strip()
        if not stripped.startswith("/"):
            return None
        head, _, args = stripped.partition(" ")
        name = head[1:].strip().lower()
        if not name:
            name = "help"
        command = self._commands.get(name)
        if command is None:
            return None
        return command, args.strip()

    async def execute(self, text: str, ctx: CommandContext) -> CommandResult:
        if not text.strip().startswith("/"):
            return CommandResult(handled=False)

        parsed = self.resolve(text)
        if parsed is None:
            name = text.strip().split()[0][1:] or ""
            similar = difflib.get_close_matches(name, self.names(), n=3)
            hint = f" 相似命令：{', '.join('/' + s for s in similar)}" if similar else ""
            return CommandResult(
                action="continue",
                message=f"未知命令 /{name}。输入 /help 查看全部命令。{hint}",
            )

        command, args = parsed
        outcome = command.handler(args, ctx)
        if inspect.isawaitable(outcome):
            outcome = await outcome
        result: CommandResult = outcome
        result.immediate = command.immediate
        return result


# ── 内置命令实现 ────────────────────────────────────────────
def _help(args: str, ctx: CommandContext) -> CommandResult:
    c = ctx.console
    c.line()
    c.line(c.style("可用 Slash 命令", "bold", "cyan"))
    c.rule()
    commands = ctx.registry.commands if ctx.registry else []
    width = max((len(cmd.name) + len(cmd.usage) for cmd in commands), default=20)
    for cmd in commands:
        label = "/" + cmd.name + (f" {cmd.usage}" if cmd.usage else "")
        c.line(f"  {label:<{width + 4}}  {cmd.description}")
    c.rule()
    c.dim("提示：命令只在消息开头识别；也可直接输入 exit / quit 退出。")
    return CommandResult(action="continue", immediate=True)


def _exit(args: str, ctx: CommandContext) -> CommandResult:
    return CommandResult(action="exit", message="👋 Goodbye!")


def _clear(args: str, ctx: CommandContext) -> CommandResult:
    ctx.app.reset_conversation()
    return CommandResult(action="clear", message="🧹 对话上下文已清空，已开启新会话。")


async def _compact(args: str, ctx: CommandContext) -> CommandResult:
    ctx.console.info("🧠 正在整合记忆…")
    ok = await ctx.app.consolidate_memory()
    return CommandResult(
        action="continue",
        message="✅ 记忆整合完成" if ok else "⚠️ 记忆整合未完成（详见 stderr）",
    )


def _status(args: str, ctx: CommandContext) -> CommandResult:
    c = ctx.console
    c.line()
    c.line(c.style("会话状态", "bold", "cyan"))
    c.rule()
    for key, value in ctx.app.status().items():
        c.key_value(key, value)
    c.rule()
    return CommandResult(action="continue", immediate=True)


async def _model(args: str, ctx: CommandContext) -> CommandResult:
    if not args.strip():
        s = ctx.app.status()
        return CommandResult(
            action="continue", immediate=True,
            message=f"Architect={s['architect_model']}  Coder={s['coder_model']}\n"
                    f"用法：/model <name>  或 /model arch=<name> coder=<name>",
        )
    parts = args.split()
    if len(parts) == 1:
        ok, msg = await ctx.app.set_model(model=parts[0])
    else:
        arch = next((p.split("=", 1)[1] for p in parts if p.startswith("arch=")), None)
        coder = next((p.split("=", 1)[1] for p in parts if p.startswith("coder=")), None)
        ok, msg = await ctx.app.set_model(architect=arch, coder=coder)
    return CommandResult(action="continue", message=("✅ " if ok else "❌ ") + msg)


async def _sandbox(args: str, ctx: CommandContext) -> CommandResult:
    if not args.strip():
        return CommandResult(
            action="continue", immediate=True,
            message=f"当前沙箱：{ctx.app.status()['sandbox']}\n"
                    "用法：/sandbox read_only | workspace_write | full_access",
        )
    ok, msg = await ctx.app.set_sandbox(args.strip())
    return CommandResult(action="continue", message=("✅ " if ok else "❌ ") + msg)


async def _workspace(args: str, ctx: CommandContext) -> CommandResult:
    if not args.strip():
        return CommandResult(
            action="continue", immediate=True,
            message=f"当前工作区：{ctx.app.status()['workspace']}\n用法：/workspace <path>",
        )
    ok, msg = await ctx.app.set_workspace(args.strip())
    return CommandResult(action="continue", message=("✅ " if ok else "❌ ") + msg)


def _cost(args: str, ctx: CommandContext) -> CommandResult:
    usage = ctx.app.usage()
    lines = [c for c in [f"  {k}: {v}" for k, v in usage.items()]]
    return CommandResult(action="continue", immediate=True,
                         message="Token / API 用量\n" + "\n".join(lines))


def _history(args: str, ctx: CommandContext) -> CommandResult:
    items = ctx.app.history
    try:
        limit = int(args.strip()) if args.strip() else 10
    except ValueError:
        limit = 10
    shown = items[-limit:]
    if not shown:
        return CommandResult(action="continue", immediate=True, message="本进程暂无对话记录。")
    text = "\n".join(f"  {i + 1}. {line[:160]}" for i, line in enumerate(shown))
    return CommandResult(action="continue", immediate=True,
                         message=f"最近 {len(shown)} 条输入：\n{text}")


def _sessions(args: str, ctx: CommandContext) -> CommandResult:
    records = ctx.app.list_sessions()
    if not records:
        return CommandResult(action="continue", immediate=True, message="当前工作目录暂无历史会话。")
    lines = [f"  {r.id}  turns={len(r.turns)}  updated={int(r.updated_at)}" for r in records[:20]]
    return CommandResult(action="continue", immediate=True,
                         message="历史会话（--resume <id> 恢复）：\n" + "\n".join(lines))


def _doctor(args: str, ctx: CommandContext) -> CommandResult:
    c = ctx.console
    c.line()
    c.line(c.style("环境与终端自检", "bold", "cyan"))
    c.rule()
    for label, ok, detail in ctx.app.doctor_report():
        mark = c.style("[OK]", "green") if ok else c.style("[--]", "yellow")
        c.line(f"  {mark} {label}: {detail}")
    c.rule()
    return CommandResult(action="continue", immediate=True)


def _terminal(args: str, ctx: CommandContext) -> CommandResult:
    caps = ctx.console.caps
    return CommandResult(action="continue", immediate=True,
                         message=f"终端画像：{caps.describe()}\n"
                                 "可用环境变量：NO_COLOR / FORCE_COLOR / AUTOCODER_ASCII / "
                                 "AUTOCODER_SIMPLE_INPUT")


def _memory(args: str, ctx: CommandContext) -> CommandResult:
    summary = ctx.app.memory_summary()
    return CommandResult(action="continue", immediate=True,
                         message=summary[:2000] if summary else "暂无记忆摘要（新工作区）。")


def _skills(args: str, ctx: CommandContext) -> CommandResult:
    try:
        from autocoder.skills import list_skills
        names = [s.get("name", "") for s in list_skills()]
    except Exception as exc:
        return CommandResult(action="continue", immediate=True, message=f"读取技能失败：{exc}")
    return CommandResult(action="continue", immediate=True,
                         message="已加载技能：" + (", ".join(names) if names else "无"))


def _version(args: str, ctx: CommandContext) -> CommandResult:
    return CommandResult(action="continue", immediate=True,
                         message=f"AutoCoder {__version__}")


def build_registry() -> CommandRegistry:
    registry = CommandRegistry()
    registry.register(Command("help", "显示全部命令", _help, aliases=("h", "?"), immediate=True))
    registry.register(Command("exit", "退出交互会话", _exit, aliases=("quit", "q")))
    registry.register(Command("clear", "清空对话上下文并开启新会话", _clear, aliases=("new",)))
    registry.register(Command("compact", "立即整合记忆", _compact, usage="[focus]"))
    registry.register(Command("status", "查看会话/模型/工作区状态", _status, immediate=True))
    registry.register(Command("model", "查看或切换模型", _model, usage="[name]"))
    registry.register(Command("sandbox", "查看或切换沙箱级别", _sandbox, usage="[mode]"))
    registry.register(Command("workspace", "查看或切换工作区", _workspace, usage="[path]"))
    registry.register(Command("cost", "查看 token / API 用量", _cost, aliases=("usage",), immediate=True))
    registry.register(Command("history", "查看本进程输入历史", _history, usage="[n]", immediate=True))
    registry.register(Command("sessions", "列出可恢复会话", _sessions, immediate=True))
    registry.register(Command("doctor", "环境与终端能力自检", _doctor, immediate=True))
    registry.register(Command("terminal", "显示当前终端能力画像", _terminal, immediate=True))
    registry.register(Command("memory", "显示记忆摘要", _memory, immediate=True))
    registry.register(Command("skills", "列出已加载技能", _skills, immediate=True))
    registry.register(Command("version", "显示版本", _version, immediate=True))
    return registry


__all__ = [
    "CommandRegistry", "Command", "CommandResult", "CommandContext",
    "build_registry",
]
