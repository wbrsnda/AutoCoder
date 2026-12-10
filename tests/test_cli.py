"""
统一入口层单测（不连接 LLM、不启动 MCP Server）。

覆盖：终端能力探测与降级、CLI 参数与模式判定、会话存储、Slash 命令、
headless 三种输出格式与退出码、多行输入续行、工作区锚定。
运行：``.venv/bin/python -m unittest discover -s tests -v``
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from types import SimpleNamespace

from autocoder.cli import __version__ as CLI_VERSION
from autocoder.cli.app import AutoCoderApp, TurnResult
from autocoder.cli.args import (
    CliUsageError, EXIT_ERROR, EXIT_INTERRUPTED, EXIT_LIMIT, EXIT_OK,
    EXIT_USAGE, Options, resolve,
)
from autocoder.cli.commands import CommandContext, build_registry
from autocoder.cli.console import Console, detect_capabilities
from autocoder.cli.headless import run_headless
from autocoder.cli.input import InputReader
from autocoder.cli.paths import resolve_workspace, runtime_root
from autocoder.cli.session import InteractiveSession
from autocoder.cli.sessions import SessionStore


def caps(**overrides):
    base = detect_capabilities()
    return replace(base, **overrides)


def make_console(*, color=False, emoji=False):
    c = caps(supports_color=color, supports_emoji=emoji)
    return Console(c, out=io.StringIO(), err=io.StringIO()), c


class FakeEvent:
    def __init__(self, type_, payload=None, turn_id="turn-1"):
        self.type = type_
        self.payload = payload or {}
        self.turn_id = turn_id


class FakeApp:
    """只实现 headless / 命令层需要的接口。"""

    def __init__(self, result: TurnResult):
        self.result = result
        self.prompts: list[str] = []

    def status(self):
        return {
            "version": CLI_VERSION,
            "architect_model": "test-arch",
            "coder_model": "test-coder",
            "workspace": "/tmp/ws",
            "sandbox": "workspace_write",
            "session_id": "sess-1",
            "thread_id": "main_session",
            "turns_this_process": 0,
            "session_turns": 0,
            "max_tool_calls": 15,
        }

    def usage(self):
        return {"api_calls": 2, "cum_input": 100, "cum_output": 50}

    @property
    def history(self):
        return ["first question", "second question"]

    def list_sessions(self):
        return []

    def doctor_report(self):
        return [("版本", True, CLI_VERSION)]

    def memory_summary(self):
        return "测试摘要"

    def reset_conversation(self):
        return None

    async def abort(self):
        return None

    async def run_turn(self, prompt, on_event=None):
        self.prompts.append(prompt)
        if on_event:
            for ev in (
                FakeEvent("turn_started", {"user_input": prompt}),
                FakeEvent("phase_changed", {"phase": "architecture"}),
                FakeEvent("agent_message", {"role": "architect", "content": "ANSWER"}),
                FakeEvent("tool_call_started", {"tool_name": "mcp_read_file", "args": {}}),
                FakeEvent("tool_call_finished", {"tool_name": "mcp_read_file", "success": True}),
                FakeEvent("turn_completed", {"summary": "ANSWER"}),
            ):
                on_event(ev)
        return self.result


# ── 终端能力 ────────────────────────────────────────────────
class TestConsole(unittest.TestCase):
    def test_no_color_disables_ansi(self):
        c = detect_capabilities(no_color=True)
        self.assertFalse(c.supports_color)

    def test_force_color_wins_over_no_color(self):
        c = detect_capabilities(no_color=True, force_color=True)
        self.assertTrue(c.supports_color)

    def test_ascii_disables_emoji(self):
        c = detect_capabilities(ascii_only=True)
        self.assertFalse(c.supports_emoji)

    def test_sanitize_emoji_and_ansi(self):
        console, _ = make_console(color=False, emoji=False)
        self.assertEqual(console.sanitize("🚀 ✅ \033[31mred\033[0m"), "[*] [OK] red")

    def test_sanitize_keeps_emoji_when_supported(self):
        console, _ = make_console(color=False, emoji=True)
        self.assertIn("🚀", console.sanitize("🚀"))

    def test_result_goes_to_stdout_progress_to_stderr(self):
        console, _ = make_console()
        with console.progress_to_stderr():
            print("engine progress")
        console.emit_result("FINAL")
        self.assertIn("engine progress", console.err.getvalue())
        self.assertEqual(console.out.getvalue(), "FINAL\n")

    def test_sanitize_stdout_degrades_emoji(self):
        console, _ = make_console(color=False, emoji=False)
        with console.sanitize_stdout():
            print("🚀 booting")
        self.assertEqual(console.out.getvalue(), "[*] booting\n")
        self.assertIsNot(sys.stdout, console.out)  # 上下文退出后已恢复原始 stdout

    def test_caps_describe_contains_key_fields(self):
        text = caps().describe()
        for key in ("platform=", "tty=", "color=", "encoding="):
            self.assertIn(key, text)


# ── 参数与模式 ──────────────────────────────────────────────
class TestArgs(unittest.TestCase):
    def setUp(self):
        self.tty = caps(stdin_is_tty=True, is_tty=True)
        self.pipe = caps(stdin_is_tty=False, is_tty=False)

    def test_version_and_doctor_short_circuit(self):
        self.assertEqual(resolve(["--version"], self.pipe).mode, "version")
        self.assertEqual(resolve(["--doctor"], self.pipe).mode, "doctor")
        self.assertEqual(resolve(["--list-sessions"], self.pipe).mode, "list_sessions")

    def test_explicit_print_is_headless(self):
        o = resolve(["-p", "hello world"], self.tty)
        self.assertTrue(o.is_headless)
        self.assertEqual(o.prompts, ["hello world"])

    def test_positional_query_is_interactive(self):
        o = resolve(["分析", "项目结构"], self.tty)
        self.assertEqual(o.mode, "interactive")
        self.assertEqual(o.initial_prompt, "分析 项目结构")

    def test_output_format_forces_headless(self):
        o = resolve(["--output-format", "json", "list TODOs"], self.tty)
        self.assertTrue(o.is_headless)
        self.assertEqual(o.output_format, "json")
        self.assertEqual(o.prompts, ["list TODOs"])

    def test_prompt_interactive_forces_interactive(self):
        o = resolve(["-i", "explain"], self.pipe)
        self.assertEqual(o.mode, "interactive")
        self.assertEqual(o.initial_prompt, "explain")

    def test_no_prompt_raises_usage_error(self):
        with self.assertRaises(CliUsageError):
            resolve(["-p"], self.tty)

    def test_stdin_is_additional_context(self):
        with patch.object(sys, "stdin", io.StringIO("error log here")):
            o = resolve(["-p", "定位根因"], self.pipe)
        self.assertEqual(len(o.prompts), 1)
        self.assertIn("定位根因", o.prompts[0])
        self.assertIn("[STDIN CONTEXT]", o.prompts[0])
        self.assertIn("error log here", o.prompts[0])

    def test_stdin_only_becomes_prompt(self):
        with patch.object(sys, "stdin", io.StringIO("只从管道来")):
            o = resolve(["-p"], self.pipe)
        self.assertEqual(o.prompts, ["只从管道来"])

    def test_stream_json_input_multiple_turns(self):
        lines = "\n".join([
            json.dumps({"type": "user", "message": {"role": "user", "content": [
                {"type": "text", "text": "第一步"}]}}),
            json.dumps({"type": "user", "text": "第二步"}),
            json.dumps({"type": "system", "text": "忽略我"}),
        ]) + "\n"
        with patch.object(sys, "stdin", io.StringIO(lines)):
            o = resolve(["-p", "--input-format", "stream-json"], self.pipe)
        self.assertEqual(o.prompts, ["第一步", "第二步"])

    def test_bad_stream_json_is_usage_error(self):
        with patch.object(sys, "stdin", io.StringIO("{not json}\n")):
            with self.assertRaises(CliUsageError):
                resolve(["-p", "--input-format", "stream-json"], self.pipe)

    def test_non_tty_without_input_is_headless(self):
        with patch.object(sys, "stdin", io.StringIO("piped task")):
            o = resolve([], self.pipe)
        self.assertTrue(o.is_headless)
        self.assertEqual(o.prompts, ["piped task"])

    def test_config_overrides(self):
        o = resolve([
            "--model", "m1", "--workspace", "/tmp/w", "--sandbox", "read_only",
            "--max-tool-calls", "7", "--continue", "--session-id", "abc",
            "--append-system-prompt", "be brief", "--output-last-message", "out.txt",
            "-p", "go",
        ], self.tty)
        self.assertEqual(o.model, "m1")
        self.assertEqual(o.workspace, "/tmp/w")
        self.assertEqual(o.sandbox, "read_only")
        self.assertEqual(o.max_tool_calls, 7)
        self.assertTrue(o.continue_session)
        self.assertEqual(o.session_id, "abc")
        self.assertEqual(o.append_system_prompt, "be brief")
        self.assertEqual(o.output_last_message, "out.txt")


# ── 会话 ────────────────────────────────────────────────────
class TestSessions(unittest.TestCase):
    def test_create_list_append_recap(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(base=Path(tmp))
            ws = Path(tmp) / "ws"
            record = store.create(ws, "model-a", "s 1/unsafe")
            self.assertNotIn("/", record.id)
            store.append_turn(ws, record, "问题一", "回答一")
            store.append_turn(ws, record, "问题二", "回答二")

            items = store.list(ws)
            self.assertEqual(len(items), 1)
            self.assertEqual(len(items[0].turns), 2)
            self.assertIn("问题一", SessionStore.build_recap(items[0]))
            self.assertIsNotNone(store.latest(ws))
            self.assertIsNone(store.get(ws, "does-not-exist"))

    def test_disabled_store_does_not_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(enabled=False, base=Path(tmp))
            ws = Path(tmp) / "ws"
            record = store.create(ws, "m", "x")
            self.assertEqual(record.id, "x")
            self.assertEqual(store.list(ws), [])


# ── Slash 命令 ──────────────────────────────────────────────
class TestCommands(unittest.TestCase):
    def setUp(self):
        self.console, self.caps = make_console()
        self.registry = build_registry()
        self.ctx = CommandContext(
            app=FakeApp(TurnResult(prompt="q", message="ANSWER")),
            console=self.console,
            options=Options(),
            registry=self.registry,
        )

    def test_unknown_command(self):
        r = asyncio.run(self.registry.execute("/bogus", self.ctx))
        self.assertTrue(r.handled)
        self.assertIn("未知命令", r.message)

    def test_non_slash_is_not_a_command(self):
        r = asyncio.run(self.registry.execute("普通对话", self.ctx))
        self.assertFalse(r.handled)

    def test_exit_alias(self):
        for text in ("/exit", "/quit", "/q"):
            r = asyncio.run(self.registry.execute(text, self.ctx))
            self.assertEqual(r.action, "exit")

    def test_help_lists_commands(self):
        asyncio.run(self.registry.execute("/help", self.ctx))
        text = self.console.out.getvalue()
        for name in ("/model", "/compact", "/status", "/doctor", "/terminal"):
            self.assertIn(name, text)

    def test_immediate_commands(self):
        for text in ("/help", "/status", "/version", "/cost", "/history", "/terminal"):
            r = asyncio.run(self.registry.execute(text, self.ctx))
            self.assertTrue(r.immediate, text)

    def test_clear_is_not_immediate(self):
        r = asyncio.run(self.registry.execute("/clear", self.ctx))
        self.assertEqual(r.action, "clear")

    def test_bare_slash_is_help(self):
        parsed = self.registry.resolve("/")
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed[0].name, "help")


# ── Headless 输出 ───────────────────────────────────────────
class TestHeadless(unittest.TestCase):
    def setUp(self):
        self.console, _ = make_console()

    def test_text_output_and_exit_code(self):
        app = FakeApp(TurnResult(prompt="q", message="ANSWER", status="completed"))
        code = asyncio.run(run_headless(app, self.console, Options(
            mode="headless", prompts=["q"], output_format="text")))
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(self.console.out.getvalue().strip(), "ANSWER")

    def test_json_output_shape(self):
        app = FakeApp(TurnResult(prompt="q", message="ANSWER",
                                status="completed", duration_ms=12,
                                usage={"api_calls": 2}))
        code = asyncio.run(run_headless(app, self.console, Options(
            mode="headless", prompts=["q"], output_format="json")))
        payload = json.loads(self.console.out.getvalue())
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(payload["type"], "result")
        self.assertEqual(payload["result"], "ANSWER")
        self.assertEqual(payload["session_id"], "sess-1")
        self.assertFalse(payload["is_error"])

    def test_stream_json_is_jsonl(self):
        app = FakeApp(TurnResult(prompt="q", message="ANSWER", status="completed"))
        code = asyncio.run(run_headless(app, self.console, Options(
            mode="headless", prompts=["q"], output_format="stream-json")))
        lines = [json.loads(x) for x in self.console.out.getvalue().splitlines() if x.strip()]
        types = [e["type"] for e in lines]
        self.assertEqual(code, EXIT_OK)
        self.assertEqual(types[0], "init")
        self.assertEqual(types[-1], "final")
        self.assertIn("message", types)
        self.assertIn("item.completed", types)
        self.assertIn("turn.completed", types)

    def test_failed_turn_exit_code(self):
        app = FakeApp(TurnResult(prompt="q", status="failed", error="boom"))
        code = asyncio.run(run_headless(app, self.console, Options(
            mode="headless", prompts=["q"], output_format="json")))
        self.assertEqual(code, EXIT_ERROR)
        self.assertTrue(json.loads(self.console.out.getvalue())["is_error"])

    def test_limit_exceeded_exit_code(self):
        app = FakeApp(TurnResult(prompt="q", status="completed", limit_exceeded=True))
        code = asyncio.run(run_headless(app, self.console, Options(
            mode="headless", prompts=["q"], output_format="text")))
        self.assertEqual(code, EXIT_LIMIT)

    def test_interrupted_exit_code(self):
        app = FakeApp(TurnResult(prompt="q", status="interrupted"))
        code = asyncio.run(run_headless(app, self.console, Options(
            mode="headless", prompts=["q"], output_format="text")))
        self.assertEqual(code, EXIT_INTERRUPTED)

    def test_output_last_message_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = str(Path(tmp) / "last.txt")
            app = FakeApp(TurnResult(prompt="q", message="ANSWER"))
            asyncio.run(run_headless(app, self.console, Options(
                mode="headless", prompts=["q"], output_format="text",
                output_last_message=target)))
            self.assertEqual(Path(target).read_text("utf-8"), "ANSWER")


# ── 交互 REPL ───────────────────────────────────────────────
class SeqInputReader:
    def __init__(self, lines):
        self._lines = iter(lines)

    async def read(self, prompt="> "):
        await asyncio.sleep(0)   # 让上一轮的 asyncio.Task 有机会完成
        return next(self._lines, None)


class TestInteractiveSession(unittest.TestCase):
    def test_slash_commands_turn_and_exit(self):
        console, _ = make_console()
        app = FakeApp(TurnResult(prompt="q", message="ANSWER"))
        reader = SeqInputReader(["/version", "分析项目结构", "exit"])
        session = InteractiveSession(app, console, reader, Options())
        code = asyncio.run(session.run())
        self.assertEqual(code, 0)
        self.assertEqual(app.prompts, ["分析项目结构"])
        self.assertIn(CLI_VERSION, console.out.getvalue())
        self.assertIn("/help", console.out.getvalue())

    def test_initial_prompt_is_submitted(self):
        console, _ = make_console()
        app = FakeApp(TurnResult(prompt="q", message="ANSWER"))
        reader = SeqInputReader(["exit"])
        session = InteractiveSession(app, console, reader, Options(initial_prompt="开局任务"))
        asyncio.run(session.run())
        self.assertIn("开局任务", app.prompts)

    def test_eof_ends_session(self):
        console, _ = make_console()
        app = FakeApp(TurnResult(prompt="q", message="ANSWER"))
        reader = SeqInputReader([])
        session = InteractiveSession(app, console, reader, Options())
        self.assertEqual(asyncio.run(session.run()), 0)
        self.assertIn("EOF", console.out.getvalue())


# ── App 适配层（复用通用运行时的事件协议）─────────────────────
class StubEngine:
    """模拟 AgentEngine.stream_turn() 的事件流，不启动真实引擎。"""

    def __init__(self):
        self.injected = []
        self._session_ctx = SimpleNamespace(injected_messages=self.injected)

    async def stream_turn(self, prompt, thread_id="main_session"):
        yield FakeEvent("turn_started", {"user_input": prompt})
        yield FakeEvent("agent_message", {"role": "coder", "content": "中间产物"})
        yield FakeEvent("agent_message", {"role": "architect", "content": "FINAL ANSWER"})
        yield FakeEvent("tool_call_finished", {"tool_name": "mcp_read_file", "success": True})
        yield FakeEvent("turn_completed", {"summary": "FIN"})

    def get_state(self):
        return {"token": {"api_calls": 1, "cum_input": 10, "cum_output": 5}}

    async def interrupt(self):
        return None


class TestAppAdapter(unittest.TestCase):
    def setUp(self):
        self.console, self.caps = make_console()

    def _app(self, **kw):
        opts = Options(no_session_persistence=True, **kw)
        app = AutoCoderApp(opts, self.console, self.caps)
        app.engine = StubEngine()
        app.workspace = Path("/tmp/stub-ws")
        return app

    def test_prefers_full_architect_message_over_truncated_summary(self):
        app = self._app()
        result = asyncio.run(app.run_turn("请分析"))
        self.assertEqual(result.message, "FINAL ANSWER")
        self.assertEqual(result.status, "completed")
        self.assertEqual(len(result.tool_calls), 1)
        self.assertEqual(result.usage["api_calls"], 1)

    def test_append_system_prompt_injected_once(self):
        app = self._app(append_system_prompt="只输出结论")
        asyncio.run(app.run_turn("第一轮"))
        asyncio.run(app.run_turn("第二轮"))
        injected = app.engine.injected
        self.assertEqual(len(injected), 1)
        self.assertIn("只输出结论", injected[0].content)
        self.assertEqual(injected[0].name, "SystemRuntime")

    def test_history_records_prompts(self):
        app = self._app()
        asyncio.run(app.run_turn("A"))
        asyncio.run(app.run_turn("B"))
        self.assertEqual(app.history, ["A", "B"])


# ── 输入与路径 ──────────────────────────────────────────────
class TestInputAndPaths(unittest.TestCase):
    def test_backslash_continuation(self):
        console, c = make_console()
        reader = InputReader(console, c, Options(simple_input=True))
        lines = iter(["line one \\", "line two"])
        reader._read_one = lambda prompt: asyncio.sleep(0, result=next(lines))
        self.assertEqual(asyncio.run(reader.read()), "line one \nline two")

    def test_workspace_is_anchored_to_project_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = os.getcwd()
            try:
                os.chdir(tmp)
                with patch.dict(os.environ, {"WORKSPACE_DIR": "./workspace"}):
                    resolved = resolve_workspace()
                self.assertEqual(resolved, (runtime_root() / "workspace").resolve())
            finally:
                os.chdir(old)

    def test_explicit_absolute_workspace(self):
        # macOS 上 /tmp 会 resolve 成 /private/tmp，比较时统一 resolve
        self.assertEqual(resolve_workspace("/tmp/custom-ws"), Path("/tmp/custom-ws").resolve())


# ── 分支独立性：本分支单独检出即可运行 ──────────────────────
class TestBranchIndependence(unittest.TestCase):
    """cli/ 不得依赖其它分支 / 并行会话提供的运行时代码。"""

    def test_cli_sources_do_not_reference_external_runtime(self):
        import autocoder.cli as cli_pkg
        cli_dir = Path(cli_pkg.__file__).resolve().parent
        offenders = []
        for path in sorted(cli_dir.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            if any(marker in text for marker in (
                "autocoder.runtime", "runtime.events", "runtime.engine",
                "from autocoder.runtime",
            )):
                offenders.append(path.name)
        self.assertEqual(offenders, [], f"cli/ 引用了外部运行时: {offenders}")

    def test_import_chain_works_with_runtime_blocked(self):
        import subprocess
        code = "\n".join([
            "import builtins",
            "_real = builtins.__import__",
            "def guard(name, *a, **k):",
            "    if name.startswith('autocoder.runtime'):",
            "        raise ImportError('external runtime unavailable')",
            "    return _real(name, *a, **k)",
            "builtins.__import__ = guard",
            "import autocoder.cli.runner",
            "import autocoder.cli.app",
            "import autocoder.cli.engine",
            "import autocoder.cli.headless",
            "import autocoder.cli.commands",
            "print('SELF_CONTAINED_OK')",
        ])
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(runtime_root()), capture_output=True, text=True, timeout=90,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("SELF_CONTAINED_OK", proc.stdout)

    def test_cli_event_is_compatible_with_stream_json(self):
        from autocoder.cli.events import CliEvent
        from autocoder.cli.headless import _map_event
        ev = CliEvent.of("agent_message", "turn-9", role="architect", content="done")
        mapped = _map_event(ev)
        self.assertEqual(mapped["type"], "message")
        self.assertEqual(mapped["turn_id"], "turn-9")
        self.assertEqual(mapped["content"], "done")

    def test_engine_exposes_required_interface(self):
        from autocoder.cli.engine import CliAgentEngine
        for name in ("start", "stop", "interrupt", "stream_turn", "get_state"):
            self.assertTrue(callable(getattr(CliAgentEngine, name, None)), name)
        eng = CliAgentEngine(workspace_dir=tempfile.gettempdir())
        for name in ("file_tracker", "token_tracker", "_session_ctx", "mem_workspace"):
            self.assertTrue(hasattr(eng, name), name)
        self.assertEqual(eng.get_state()["workspace"], tempfile.gettempdir())


if __name__ == "__main__":
    unittest.main(verbosity=2)
