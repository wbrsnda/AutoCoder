"""
命令行参数定义与运行模式解析。

对齐业界主流 Agent CLI 的入口约定：
- Claude Code：``-p/--print``、``--output-format text|json|stream-json``、
  ``-c/--continue``、``-r/--resume``、stdin 管道、``--max-turns``、``--verbose``
- Codex CLI：``exec`` 非交互、进度走 stderr / 结果走 stdout、``--json`` JSONL
- Gemini CLI：非 TTY 自动进入 headless、``-i`` 带初始提示词进入交互、
  ``--list-sessions``、``--output-format``、``/help`` 等 slash 命令
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from typing import Optional

from autocoder.cli import __version__
from autocoder.cli.console import TerminalCapabilities

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 42          # 对齐 Gemini CLI：输入/参数错误
EXIT_LIMIT = 53          # 对齐 Gemini CLI：轮次上限
EXIT_INTERRUPTED = 130   # 128 + SIGINT

OUTPUT_FORMATS = ("text", "json", "stream-json")
INPUT_FORMATS = ("text", "stream-json")
SANDBOX_MODES = ("read_only", "workspace_write", "full_access")

_EPILOG = """\
示例：
  autocoder                                 # 交互 REPL（任意终端，含 cmd.exe）
  autocoder "分析项目结构"                    # 带初始提示词进入交互
  autocoder -p "解释 src/main.py"            # 非交互：打印结果并退出
  cat error.log | autocoder -p "定位根因"     # stdin 作为附加上下文
  autocoder -p "列出 TODO" --output-format json | jq .result
  autocoder -p "重构" --output-format stream-json
  autocoder -c "继续上一轮"                   # 恢复最近会话
  autocoder --resume <session-id> -p "补测试"
  autocoder --list-sessions
  autocoder --doctor                        # 环境与终端能力自检

交互内命令（输入 / 查看全部）：
  /help /status /model /compact /cost /history /sessions
  /doctor /terminal /memory /skills /clear /exit

环境变量：NO_COLOR FORCE_COLOR TERM=dumb AUTOCODER_ASCII
         AUTOCODER_SIMPLE_INPUT AUTOCODER_HOME AUTOCODER_CONFIG_DIR
"""


class CliUsageError(Exception):
    """参数/输入错误，对应退出码 42。"""


@dataclass
class Options:
    """一次启动的完整意图，由 runner 消费。"""

    mode: str = "interactive"       # interactive | headless | version | doctor | list_sessions
    prompts: list[str] = field(default_factory=list)
    initial_prompt: Optional[str] = None
    output_format: str = "text"
    input_format: str = "text"
    append_system_prompt: Optional[str] = None
    output_last_message: Optional[str] = None

    model: Optional[str] = None
    architect_model: Optional[str] = None
    coder_model: Optional[str] = None
    workspace: Optional[str] = None
    sandbox: Optional[str] = None
    max_tool_calls: Optional[int] = None

    continue_session: bool = False
    resume: Optional[str] = None
    session_id: Optional[str] = None
    list_sessions: bool = False
    no_session_persistence: bool = False

    verbose: bool = False
    quiet: bool = False
    version: bool = False
    doctor: bool = False
    eval_file: Optional[str] = None

    no_color: bool = False
    force_color: bool = False
    ascii_only: bool = False
    simple_input: bool = False

    @property
    def is_headless(self) -> bool:
        return self.mode == "headless"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="autocoder",
        description="AutoCoder — 本地双 Agent 代码协作系统（统一多终端入口）",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "query", nargs="*",
        help="初始提示词。交互模式下首轮自动提交；headless 模式下作为任务指令",
    )

    mode = parser.add_argument_group("运行模式")
    mode.add_argument(
        "-p", "--print", nargs="?", const="", default=None, metavar="PROMPT",
        help="非交互模式：执行后打印结果并退出。省略 PROMPT 时从 stdin 读取",
    )
    mode.add_argument(
        "-i", "--prompt-interactive", metavar="PROMPT",
        help="执行提示词后继续停留在交互模式（对齐 Gemini CLI -i）",
    )
    mode.add_argument(
        "--no-interactive", action="store_true",
        help="强制非交互（即使 stdin 是 TTY），用于脚本/CI",
    )

    io_group = parser.add_argument_group("输入输出")
    io_group.add_argument(
        "-o", "--output-format", choices=OUTPUT_FORMATS, default="text",
        help="headless 输出格式：text(默认) / json(单个对象) / stream-json(JSONL 事件流)",
    )
    io_group.add_argument(
        "--input-format", choices=INPUT_FORMATS, default="text",
        help="headless 输入格式：text(默认) / stream-json(每行一个 user 消息)",
    )
    io_group.add_argument(
        "--append-system-prompt", metavar="TEXT",
        help="追加到会话级约束指令（脚本/CI 中注入额外要求）",
    )
    io_group.add_argument(
        "--output-last-message", metavar="FILE",
        help="把最终回复额外写入文件（对齐 Codex CLI -o）",
    )

    cfg = parser.add_argument_group("运行配置")
    cfg.add_argument("--model", metavar="NAME", help="同时覆盖 Architect 与 Coder 模型")
    cfg.add_argument("--architect-model", metavar="NAME", help="单独覆盖 Architect 模型")
    cfg.add_argument("--coder-model", metavar="NAME", help="单独覆盖 Coder 模型")
    cfg.add_argument("--workspace", metavar="PATH", help="工作区目录（默认锚定项目根，不再依赖 CWD）")
    cfg.add_argument("--sandbox", choices=SANDBOX_MODES, help="沙箱权限级别")
    cfg.add_argument("--max-tool-calls", type=int, metavar="N", help="单轮工具调用预算（默认 15）")

    sess = parser.add_argument_group("会话")
    sess.add_argument(
        "-c", "--continue", dest="continue_session", action="store_true",
        help="恢复当前工作目录最近一次会话",
    )
    sess.add_argument("-r", "--resume", metavar="SESSION_ID", help="恢复指定会话")
    sess.add_argument("--session-id", metavar="ID", help="使用固定会话 ID（不存在则创建）")
    sess.add_argument("--list-sessions", action="store_true", help="列出当前工作目录的会话并退出")
    sess.add_argument(
        "--no-session-persistence", action="store_true",
        help="本次运行不读写会话记录（对齐 Claude Code）",
    )

    misc = parser.add_argument_group("显示与终端")
    misc.add_argument("--version", action="store_true", help="显示版本并退出")
    misc.add_argument("--doctor", action="store_true", help="环境与终端能力自检并退出")
    misc.add_argument("--eval", dest="eval_file", metavar="FILE",
                      help="批量评测：运行 JSON/JSONL 用例并输出成功率/步数/耗时报告")
    misc.add_argument("-v", "--verbose", action="store_true", help="输出详细诊断")
    misc.add_argument("-q", "--quiet", action="store_true", help="尽量减少非必要输出")
    misc.add_argument("--no-color", action="store_true", help="禁用 ANSI 颜色")
    misc.add_argument("--force-color", action="store_true", help="强制启用 ANSI 颜色（即使非 TTY）")
    misc.add_argument("--ascii", dest="ascii_only", action="store_true", help="纯 ASCII 输出，禁用 emoji")
    misc.add_argument(
        "--simple-input", action="store_true",
        help="强制使用最朴素的 input() 读取（传统 cmd.exe / 无 TTY 环境更稳）",
    )
    return parser


def _parse_stream_json(text: str) -> list[str]:
    """解析 Claude Code 风格的 JSONL 用户输入。"""
    result: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise CliUsageError(f"--input-format stream-json 解析失败: {exc}") from exc

        if obj.get("type") not in (None, "user"):
            continue
        chunk: Optional[str] = None
        message = obj.get("message")
        if isinstance(message, dict):
            content = message.get("content")
            if isinstance(content, str):
                chunk = content
            elif isinstance(content, list):
                parts = [
                    str(item.get("text", ""))
                    for item in content
                    if isinstance(item, dict) and item.get("type") == "text"
                ]
                chunk = "".join(parts)
        if chunk is None:
            chunk = obj.get("text") or obj.get("content")
        if isinstance(chunk, str) and chunk.strip():
            result.append(chunk.strip())
    return result


def _read_stdin(caps: TerminalCapabilities) -> str:
    if caps.stdin_is_tty:
        return ""
    try:
        return sys.stdin.read()
    except (OSError, UnicodeError) as exc:
        raise CliUsageError(f"读取 stdin 失败: {exc}") from exc


def _build_prompts(args: argparse.Namespace, caps: TerminalCapabilities) -> list[str]:
    piped = _read_stdin(caps)

    if args.input_format == "stream-json":
        prompts = _parse_stream_json(piped)
        if args.print and args.print.strip():
            prompts.insert(0, args.print.strip())
        if args.query:
            prompts.insert(0, " ".join(args.query).strip())
        prompts = [p for p in prompts if p.strip()]
        if not prompts:
            raise CliUsageError("--input-format stream-json 需要 stdin 提供至少一条 user 消息")
        return prompts

    instruction = (args.print or "").strip()
    if not instruction and args.query:
        instruction = " ".join(args.query).strip()

    parts: list[str] = []
    if instruction:
        parts.append(instruction)
    if piped.strip():
        # Codex 语义：参数是指令，管道内容是附加上下文
        if instruction:
            parts.append("[STDIN CONTEXT]\n" + piped.strip())
        else:
            parts.append(piped.strip())

    if not parts:
        raise CliUsageError(
            "headless 模式需要任务内容：使用 -p \"...\"、位置参数，或通过 stdin 管道传入"
        )
    return ["\n\n".join(parts)]


def resolve(argv: list[str] | None, caps: TerminalCapabilities) -> Options:
    """把命令行 + 终端能力解析成可执行的 Options。"""
    parser = build_parser()
    args = parser.parse_args(argv)

    opts = Options(
        output_format=args.output_format,
        input_format=args.input_format,
        append_system_prompt=args.append_system_prompt,
        output_last_message=args.output_last_message,
        model=args.model,
        architect_model=args.architect_model,
        coder_model=args.coder_model,
        workspace=args.workspace,
        sandbox=args.sandbox,
        max_tool_calls=args.max_tool_calls,
        continue_session=args.continue_session,
        resume=args.resume,
        session_id=args.session_id,
        list_sessions=args.list_sessions,
        no_session_persistence=args.no_session_persistence,
        verbose=args.verbose,
        quiet=args.quiet,
        version=args.version,
        doctor=args.doctor,
        no_color=args.no_color,
        force_color=args.force_color,
        ascii_only=args.ascii_only,
        simple_input=args.simple_input or bool(os.getenv("AUTOCODER_SIMPLE_INPUT")),
        eval_file=args.eval_file,
    )

    if opts.version:
        opts.mode = "version"
        return opts
    if opts.doctor:
        opts.mode = "doctor"
        return opts
    if opts.list_sessions:
        opts.mode = "list_sessions"
        return opts
    if opts.eval_file:
        opts.mode = "eval"
        return opts

    # ── 模式判定：非 TTY / 结构化输出 / -p 都会进入 headless ──
    positional = " ".join(args.query).strip()
    wants_headless = (
        args.print is not None
        or args.no_interactive
        or args.output_format != "text"
        or args.input_format != "text"
        or not caps.stdin_is_tty
    )
    if args.prompt_interactive is not None:
        wants_headless = False  # -i 明确要求停留在交互模式

    if wants_headless:
        opts.mode = "headless"
        opts.prompts = _build_prompts(args, caps)
        return opts

    opts.mode = "interactive"
    initial = (args.prompt_interactive or "").strip() or positional
    opts.initial_prompt = initial or None
    return opts


__all__ = [
    "Options", "CliUsageError", "build_parser", "resolve",
    "EXIT_OK", "EXIT_ERROR", "EXIT_USAGE", "EXIT_LIMIT", "EXIT_INTERRUPTED",
]
