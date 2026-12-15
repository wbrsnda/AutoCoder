"""
终端能力探测与统一输出层。

解决的问题
----------
现有引擎内部有大量直接 ``print()``，且输出里带 emoji / ANSI。直接在 cmd.exe、
CI 管道（非 TTY）、重定向到文件等场景运行会出现：乱码、方块、ANSI 转义符被
当成文本、以及结构化输出被进度日志污染。

方案（对齐 Claude Code / Codex CLI 的约定）：
1. 先探测终端能力：TTY、颜色、emoji、宽度、编码、Windows ConPTY / 传统控制台。
2. 所有输出经 ``Console`` 统一走：自动降级 emoji / ANSI、安全写入（绝不因编码抛异常）。
3. headless 模式下用 ``progress_to_stderr()`` 把引擎的 ``print()`` 全部改道 stderr，
   stdout 只留最终结果，保证 ``autocoder -p "..." | jq`` 这类管道可用。

环境变量约定（业界通用）：
``NO_COLOR``、``FORCE_COLOR``、``CLICOLOR``、``CLICOLOR_FORCE``、``TERM=dumb``、
``AUTOCODER_ASCII``、``AUTOCODER_SIMPLE_INPUT``。
"""
from __future__ import annotations

import os
import re
import shutil
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator, Optional, TextIO

ANSI: dict[str, str] = {
    "reset": "\033[0m",
    "bold": "\033[1m",
    "dim": "\033[2m",
    "red": "\033[31m",
    "green": "\033[32m",
    "yellow": "\033[33m",
    "blue": "\033[34m",
    "magenta": "\033[35m",
    "cyan": "\033[36m",
    "gray": "\033[90m",
}

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

# 传统 Windows 控制台（cp936/cp1252）无法编码 emoji，降级为 ASCII 标记。
_EMOJI_FALLBACK: dict[str, str] = {
    "🚀": "[*]", "✅": "[OK]", "❌": "[ERR]", "⚠️": "[!]", "⚠": "[!]",
    "🛡️": "[SEC]", "🛡": "[SEC]", "🧠": "[MEM]", "💡": "[TIP]", "👋": "[BYE]",
    "🔢": "[TOK]", "🏛️": "[ARCH]", "🏛": "[ARCH]", "💻": "[CODER]",
    "🔧": "[TOOL]", "📋": "[REPORT]", "🔎": "[IN]", "🛠️": "[TOOLS]",
    "📊": "[STAT]", "🔭": "[TRACE]", "🚪": "[GATE]", "🧭": "[PLAN]",
    "✂️": "[TRUNC]", "🟠": "[ABORT]", "🟡": "[CANCEL]", "📌": "[MARK]",
    "📨": "[QUEUE]", "🔄": "[RESET]", "🔍": "[FIND]", "🚫": "[BLOCK]",
    "🧑": "You", "😀": "",
}

# 兜底：不在映射表里的 emoji / 变体选择符 / 零宽连接符，统一降级为 [*] 或移除。
_EMOJI_FALLBACK_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0000FE0F\U0000200D]"
)


def _enable_windows_vt() -> bool:
    """尝试开启 Windows 控制台的 VT(ANSI) 解析；失败时回退到 colorama。"""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = wintypes.DWORD()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
        if mode.value & ENABLE_VIRTUAL_TERMINAL_PROCESSING:
            return True
        return bool(kernel32.SetConsoleMode(
            handle, mode.value | ENABLE_VIRTUAL_TERMINAL_PROCESSING
        ))
    except Exception:
        return False


def _try_colorama() -> bool:
    """旧版 Windows 控制台：让 colorama 把 ANSI 转成 Win32 API 调用。"""
    if sys.platform != "win32":
        return False
    try:
        from colorama import just_fix_windows_console
        just_fix_windows_console()
        return True
    except Exception:
        return False


def configure_stdio() -> None:
    """
    让管道/重定向场景不因本地代码页（中文 Windows 的 cp936）崩掉。

    - 控制台 TTY：保留原生编码（Windows 控制台用 WriteConsoleW，Unicode 正常显示）
    - 管道/文件：强制 UTF-8 + errors=replace，保证 ``autocoder -p ... > out.txt`` 可用
    """
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None:
            continue
        try:
            if os.name == "nt" and not stream.isatty():
                stream.reconfigure(encoding="utf-8", errors="replace")
            else:
                stream.reconfigure(errors="replace")
        except Exception:
            pass
    try:
        sys.stdin.reconfigure(errors="replace")
    except Exception:
        pass


@dataclass(frozen=True)
class TerminalCapabilities:
    """一次探测得到的终端画像，供入口层各组件共用。"""

    platform: str
    is_tty: bool
    stdin_is_tty: bool
    supports_color: bool
    supports_emoji: bool
    width: int
    encoding: str
    term: str
    shell: str
    is_windows: bool
    conpty: bool
    legacy_console: bool

    def describe(self) -> str:
        return (
            f"platform={self.platform} tty={self.is_tty} stdin_tty={self.stdin_is_tty} "
            f"color={self.supports_color} emoji={self.supports_emoji} "
            f"width={self.width} encoding={self.encoding} term={self.term!r} "
            f"shell={self.shell!r} conpty={self.conpty} legacy={self.legacy_console}"
        )


def detect_capabilities(
    *,
    force_color: bool = False,
    no_color: bool = False,
    ascii_only: bool = False,
) -> TerminalCapabilities:
    """探测当前终端能力。纯函数式（除 Windows VT 开启外无副作用），便于单测。"""
    is_windows = sys.platform == "win32"
    out = sys.stdout
    is_tty = bool(getattr(out, "isatty", lambda: False)())
    stdin_is_tty = bool(getattr(sys.stdin, "isatty", lambda: False)())
    encoding = getattr(out, "encoding", None) or "utf-8"
    term = os.getenv("TERM", "")
    shell = (
        os.getenv("SHELL")
        or os.getenv("ComSpec")
        or os.getenv("TERM_PROGRAM")
        or "unknown"
    )
    conpty = bool(os.getenv("WT_SESSION") or os.getenv("ConEmuANSI"))

    env_no_color = bool(os.getenv("NO_COLOR"))
    env_force_color = bool(os.getenv("FORCE_COLOR") or os.getenv("CLICOLOR_FORCE"))
    clicolor_zero = os.getenv("CLICOLOR") == "0"
    term_dumb = term.lower() == "dumb"

    # ── 颜色 ──
    color = is_tty
    if is_windows and is_tty and color:
        if not _enable_windows_vt():
            if not _try_colorama():
                color = False
    if no_color or env_no_color or clicolor_zero or term_dumb:
        color = False
    if force_color or env_force_color:
        color = True  # 显式强制，即使非 TTY 也输出 ANSI（用户自己负责）
    if not is_tty and not (force_color or env_force_color):
        color = False  # 管道/CI 默认纯文本，避免污染下游解析

    # ── emoji ──
    ascii_env = ascii_only or bool(os.getenv("AUTOCODER_ASCII"))
    emoji = not (ascii_env or term_dumb)
    if emoji:
        try:
            "🚀".encode(encoding)
        except (UnicodeEncodeError, LookupError):
            emoji = False
    # 管道里保留 Unicode 是可行的（configure_stdio 已切 UTF-8），
    # 机器消费方若需要纯 ASCII 由 --ascii / AUTOCODER_ASCII 控制。
    width = shutil.get_terminal_size((80, 24)).columns
    width = max(40, min(width, 200))

    legacy_console = is_windows and is_tty and not conpty and not color

    return TerminalCapabilities(
        platform=sys.platform,
        is_tty=is_tty,
        stdin_is_tty=stdin_is_tty,
        supports_color=color,
        supports_emoji=emoji,
        width=width,
        encoding=encoding,
        term=term,
        shell=shell,
        is_windows=is_windows,
        conpty=conpty,
        legacy_console=legacy_console,
    )


class Console:
    """
    统一输出门面。

    ``out`` / ``err`` 是**原始**流（在 ``progress_to_stderr`` 改道之前保存），
    因此 ``emit_result()`` 永远能写到真正的 stdout，不受引擎 print() 影响。
    """

    def __init__(
        self,
        caps: TerminalCapabilities,
        out: Optional[TextIO] = None,
        err: Optional[TextIO] = None,
    ) -> None:
        self.caps = caps
        self.out = out or sys.stdout
        self.err = err or sys.stderr
        self._quiet = False

    # ── 基础变换 ──────────────────────────────────────────────
    def sanitize(self, text: str) -> str:
        text = str(text)
        if not self.caps.supports_color:
            text = _ANSI_RE.sub("", text)
        if not self.caps.supports_emoji:
            for emoji, fallback in _EMOJI_FALLBACK.items():
                if emoji in text:
                    text = text.replace(emoji, fallback)
            text = _EMOJI_FALLBACK_RE.sub("[*]", text)
        return text

    def style(self, text: str, *styles: str) -> str:
        if not self.caps.supports_color or not styles:
            return text
        prefix = "".join(ANSI.get(s, "") for s in styles)
        return f"{prefix}{text}{ANSI['reset']}" if prefix else text

    def _safe_write(self, stream: TextIO, text: str) -> None:
        text = self.sanitize(text)
        try:
            stream.write(text)
        except UnicodeEncodeError:
            enc = getattr(stream, "encoding", None) or "utf-8"
            try:
                stream.write(text.encode(enc, errors="replace").decode(enc, errors="replace"))
            except Exception:
                stream.write(text.encode("ascii", errors="replace").decode("ascii"))
        except Exception:
            pass

    # ── 输出 API ───────────────────────────────────────────────
    def write(self, text: str, *, stream: str = "stdout") -> None:
        self._safe_write(self.out if stream == "stdout" else self.err, text)

    def line(self, text: str = "", *, stream: str = "stdout") -> None:
        self.write(f"{text}\n", stream=stream)

    def info(self, text: str) -> None:
        self.line(self.style(text, "cyan"))

    def success(self, text: str) -> None:
        self.line(self.style(text, "green"))

    def warn(self, text: str, *, stream: str = "stderr") -> None:
        self.line(self.style(text, "yellow"), stream=stream)

    def error(self, text: str) -> None:
        self.line(self.style(text, "red", "bold"), stream="stderr")

    def dim(self, text: str, *, stream: str = "stdout") -> None:
        self.line(self.style(text, "dim"), stream=stream)

    def prompt(self, text: str) -> None:
        """打印输入提示符（不换行），用于 input() 之前的提示。"""
        self.write(text)
        try:
            self.out.flush()
        except Exception:
            pass

    def rule(self, char: str = "-") -> None:
        self.line(char * min(self.caps.width, 60))

    def banner(self, title: str, subtitle: str = "") -> None:
        self.line()
        self.line(self.style(title, "bold", "cyan"))
        if subtitle:
            self.dim(subtitle)
        self.rule()

    def key_value(self, key: str, value: Any) -> None:
        self.line(f"  {self.style(key + ':', 'dim')} {value}")

    def set_quiet(self, quiet: bool) -> None:
        self._quiet = quiet

    # ── 结果输出（永远写真正的 stdout）────────────────────────
    def emit_result(self, text: str, *, newline: bool = True) -> None:
        self._safe_write(self.out, self.sanitize(text) + ("\n" if newline else ""))
        try:
            self.out.flush()
        except Exception:
            pass

    def emit_raw(self, text: str) -> None:
        """结构化输出（JSON / JSONL）：不做 emoji 降级，直接写原始 stdout。"""
        try:
            self.out.write(text)
            self.out.flush()
        except Exception:
            pass

    # ── 引擎 print() 的emoji/ANSI 兜底（交互模式）───────────────
    @contextmanager
    def sanitize_stdout(self) -> Iterator[None]:
        """
        交互模式下把引擎内部 ``print()`` 的 emoji / ANSI 统一降级。

        只在终端不支持 emoji / 颜色时才真正生效；其余情况仍然替换流对象，
        以便 ``/model`` 等热更新产生的输出也走同一条安全写入路径。
        通过 ``__getattr__`` 把 ``fileno`` / ``buffer`` / ``isatty`` 等透传给
        原始流，避免 prompt_toolkit / rich 之类的库拿到残缺的 stdout。
        """
        saved = sys.stdout
        console = self
        target = self.out

        class _Sanitized:
            def write(self, s: str) -> int:
                console._safe_write(target, s)
                return len(s)

            def flush(self) -> None:
                try:
                    target.flush()
                except Exception:
                    pass

            def __getattr__(self, name: str) -> Any:
                return getattr(target, name)

        sys.stdout = _Sanitized()  # type: ignore[assignment]
        try:
            yield
        finally:
            sys.stdout = saved

    # ── headless 进度改道 ─────────────────────────────────────
    @contextmanager
    def progress_to_stderr(self) -> Iterator[None]:
        """
        把引擎内部所有 ``print()`` 改道到 stderr。

        对齐 Codex CLI：进度日志走 stderr，最终结果走 stdout，
        这样 ``autocoder -p "..." > result.txt`` 拿到的只有干净结果。
        """
        saved = sys.stdout
        console = self

        class _Redirect:
            def write(self, s: str) -> int:
                console._safe_write(console.err, s)
                return len(s)

            def flush(self) -> None:
                try:
                    console.err.flush()
                except Exception:
                    pass

            def isatty(self) -> bool:
                return False

            @property
            def encoding(self) -> str:
                return getattr(console.err, "encoding", None) or "utf-8"

        sys.stdout = _Redirect()  # type: ignore[assignment]
        try:
            yield
        finally:
            sys.stdout = saved


__all__ = [
    "ANSI", "Console", "TerminalCapabilities", "detect_capabilities",
    "configure_stdio",
]
