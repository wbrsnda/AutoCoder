"""集成分支补全能力的单元测试（不连接 LLM / 不起子进程）。"""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from autocoder.core.loop import AgentLoop, LoopPolicy
from autocoder.core.policy import (
    DEFAULT_APPROVAL_RULES, ApprovalRequest, Decision, PolicyEngine, PolicyRule,
    default_policy_engine,
)
from autocoder.core.providers import Completion
from autocoder.core.sandbox import SandboxExecutor, SandboxViolation
from autocoder.core.snapshot import SnapshotStore
from autocoder.core.tools import (
    ToolContext, ToolRegistry, ToolResult, ToolSpec, ToolErrorKind,
)
from autocoder.store.eval import EvalCase, EvalRunner, load_cases, make_app_runner
from autocoder.store.mcp_client import MCPToolAdapter, MCPToolInfo, load_mcp_config, to_langchain_tool
from autocoder.store.schedule import Scheduler, parse_schedule
from autocoder.store.trace import TraceStore


class _EchoTool:
    def __init__(self, name="echo", fail=False):
        self._spec = ToolSpec(name=name, description="echo", params=[
            {"name": "text", "type": "string", "required": True},
        ])
        self.calls = []
        self._fail = fail

    @property
    def spec(self):
        return self._spec

    async def run(self, args, ctx):
        self.calls.append(args)
        if self._fail:
            return ToolResult.fail("boom", ToolErrorKind.EXECUTION)
        return ToolResult.ok(f"echo:{args.get('text', '')}")


class _ScriptedProvider:
    """按脚本依次返回 Completion（可带 tool_calls）。"""

    def __init__(self, responses):
        self.model = "scripted"
        self._responses = list(responses)
        self.calls = 0

    async def ainvoke(self, messages, **kwargs):
        self.calls += 1
        if not self._responses:
            return Completion(content="done", input_tokens=1, output_tokens=1)
        r = self._responses.pop(0)
        if isinstance(r, Completion):
            return r
        return Completion(content=r, input_tokens=1, output_tokens=1)


def _tc(name, args, cid="c1"):
    return Completion(content="", tool_calls=[{"name": name, "args": args, "id": cid}])


class TestAgentLoop(unittest.TestCase):
    def test_tool_call_then_final(self):
        tool = _EchoTool("echo")
        reg = ToolRegistry()
        reg.register(tool)
        provider = _ScriptedProvider([
            _tc("echo", {"text": "hi"}),
            Completion(content="最终答案"),
        ])
        loop = AgentLoop(provider, registry=reg)
        res = asyncio.run(loop.run("say hi", thread_id="t1"))
        self.assertTrue(res.ok)
        self.assertEqual(res.message, "最终答案")
        self.assertEqual(res.tool_calls, 1)
        self.assertEqual(len(res.trace), 1)
        self.assertEqual(res.trace[0].tool_name, "echo")
        self.assertEqual(tool.calls, [{"text": "hi"}])
        self.assertEqual(res.steps, 2)

    def test_budget_exhausted(self):
        reg = ToolRegistry()
        reg.register(_EchoTool("echo"))
        provider = _ScriptedProvider([
            _tc("echo", {"text": "a"}), _tc("echo", {"text": "b"}),
            _tc("echo", {"text": "c"}),
        ])
        loop = AgentLoop(provider, registry=reg, loop_policy=LoopPolicy(max_steps=2))
        res = asyncio.run(loop.run("x"))
        self.assertFalse(res.ok)
        self.assertIn("预算耗尽", res.error)

    def test_policy_denies_tool(self):
        tool = _EchoTool("mcp_delete_file")
        reg = ToolRegistry()
        reg.register(tool)
        policy = PolicyEngine([PolicyRule(
            name="deny-del", level=Decision.DENY, tool="mcp_delete_file",
            conditions=[{"field": "text", "operator": "contains", "pattern": "x"}],
            message="禁止删除",
        )])
        provider = _ScriptedProvider([
            _tc("mcp_delete_file", {"text": "x"}), Completion(content="ok"),
        ])
        loop = AgentLoop(provider, registry=reg, policy=policy)
        res = asyncio.run(loop.run("x"))
        self.assertTrue(res.ok)
        self.assertEqual(tool.calls, [])
        self.assertFalse(res.trace[0].success)
        self.assertIn("安全策略拦截", res.trace[0].tool_result)

    def test_unknown_tool_and_provider_error(self):
        provider = _ScriptedProvider([_tc("nope", {}), Completion(content="ok")])
        loop = AgentLoop(provider, registry=ToolRegistry())
        res = asyncio.run(loop.run("x"))
        self.assertIn("未注册", res.trace[0].tool_result)

        class _Bad:
            model = "bad"
            async def ainvoke(self, messages, **kw):
                raise RuntimeError("down")

        res2 = asyncio.run(AgentLoop(_Bad()).run("x"))
        self.assertEqual(res2.status, "failed")
        self.assertIn("down", res2.error)

    def test_runtime_with_provider_and_trace(self):
        from autocoder.runtime.runtime import AgentRuntime

        with tempfile.TemporaryDirectory() as d:
            store = TraceStore(Path(d))
            reg = ToolRegistry()
            reg.register(_EchoTool("echo"))
            provider = _ScriptedProvider([
                _tc("echo", {"text": "x"}), Completion(content="fin"),
            ])
            rt = AgentRuntime(provider=provider, registry=reg, trace=store)
            res = asyncio.run(rt.run_turn("hi", thread_id="s1"))
            self.assertTrue(res.ok)
            self.assertEqual(res.message, "fin")
            self.assertGreaterEqual(len(store.read("s1")), 2)


class TestSandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)
        (self.ws / "a.txt").write_text("l1\nl2\nl3\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_read_write_list(self):
        sb = SandboxExecutor(self.ws, mode="workspace")
        self.assertEqual(sb.read("a.txt", 2, 3), "l2\nl3")
        self.assertIn("wrote", sb.write("sub/b.txt", "hi"))
        self.assertIn("appended", sb.write("sub/b.txt", "!", append=True))
        self.assertEqual(sb.read("sub/b.txt"), "hi!")
        self.assertIn("a.txt", sb.list_dir("."))

    def test_path_traversal_blocked(self):
        sb = SandboxExecutor(self.ws, mode="workspace")
        with self.assertRaises(SandboxViolation):
            sb.read("../outside.txt")
        with self.assertRaises(SandboxViolation):
            sb.write("/etc/passwd", "x")

    def test_local_restricted_readonly(self):
        sb = SandboxExecutor(self.ws, mode="local_restricted")
        self.assertEqual(sb.read("a.txt", 1, 1), "l1")
        with self.assertRaises(SandboxViolation):
            sb.write("b.txt", "x")
        res = asyncio.run(sb.run("echo hi"))
        self.assertFalse(res.success)
        self.assertEqual(res.error_kind, ToolErrorKind.PERMISSION.value)

    def test_run_command(self):
        sb = SandboxExecutor(self.ws, mode="workspace", timeout_s=5)
        res = asyncio.run(sb.run("echo hello"))
        self.assertTrue(res.success)
        self.assertEqual(res.content, "hello")
        bad = asyncio.run(sb.run("exit 3"))
        self.assertFalse(bad.success)
        self.assertIn("exit=3", bad.content)


class TestSubagentTools(unittest.TestCase):
    def test_tool_loop_and_whitelist(self):
        from autocoder.agents.subagent import SubagentRunner, SubagentSpec

        reg = ToolRegistry()
        tool = _EchoTool("echo")
        reg.register(tool)
        provider = _ScriptedProvider([
            _tc("echo", {"text": "a"}), Completion(content="final"),
        ])
        runner = SubagentRunner(provider, registry=reg)
        spec = SubagentSpec(name="s", role_prompt="role", tools=["echo"])
        res = asyncio.run(runner.run(spec, "do"))
        self.assertTrue(res.ok)
        self.assertEqual(res.output, "final")
        self.assertEqual(res.tool_calls, 1)
        self.assertEqual(tool.calls, [{"text": "a"}])

        # 不在白名单 → 工具不执行，结果里返回错误
        tool.calls.clear()
        provider2 = _ScriptedProvider([
            _tc("echo", {"text": "b"}), Completion(content="ok"),
        ])
        runner2 = SubagentRunner(provider2, registry=reg)
        spec2 = SubagentSpec(name="s", role_prompt="role", tools=["other"])
        res2 = asyncio.run(runner2.run(spec2, "do"))
        self.assertEqual(tool.calls, [])
        self.assertTrue(res2.ok)

    def test_step_limit(self):
        from autocoder.agents.subagent import SubagentRunner, SubagentSpec

        reg = ToolRegistry()
        reg.register(_EchoTool("echo"))
        provider = _ScriptedProvider([
            _tc("echo", {"text": "a"}), _tc("echo", {"text": "b"}),
        ])
        runner = SubagentRunner(provider, registry=reg, max_steps=2)
        res = asyncio.run(runner.run(
            SubagentSpec(name="s", role_prompt="r", max_steps=2), "t"
        ))
        self.assertEqual(res.status, "failed")
        self.assertIn("步数上限", res.error)


class TestPolicyAndCLIApproval(unittest.TestCase):
    def test_default_rules(self):
        self.assertTrue(any(r.name == "confirm-delete" for r in DEFAULT_APPROVAL_RULES))
        eng = default_policy_engine()
        d = asyncio.run(eng.check("mcp_delete_file", {"file_path": "a"}))
        self.assertEqual(d.decision, Decision.DENY)  # 无审批通道 fail-closed
        d2 = asyncio.run(eng.check("mcp_execute_bash", {"command": "ls -la"}))
        self.assertTrue(d2.allowed)
        d3 = asyncio.run(eng.check("mcp_execute_bash", {"command": "rm -rf /tmp/x"}))
        self.assertEqual(d3.decision, Decision.DENY)

    def test_cli_approval_callback(self):
        from autocoder.cli.app import make_cli_approval_callback
        from autocoder.cli.args import Options
        from autocoder.cli.console import Console, detect_capabilities

        req = ApprovalRequest(tool_name="mcp_delete_file", args={"file_path": "a"},
                              rule="confirm-delete", reason="删除文件前需确认")

        tty_caps = replace(detect_capabilities(), stdin_is_tty=True)
        cb = make_cli_approval_callback(Console(tty_caps), Options(mode="interactive"))
        with patch("builtins.input", return_value="y"):
            self.assertTrue(asyncio.run(cb(req)))
        with patch("builtins.input", return_value="n"):
            self.assertFalse(asyncio.run(cb(req)))

        cb_headless = make_cli_approval_callback(Console(tty_caps), Options(mode="headless"))
        self.assertFalse(asyncio.run(cb_headless(req)))


class TestAutoSnapshot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)
        (self.ws / "a.txt").write_text("v1", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _invoker(self, tool, store):
        from langchain_core.tools import tool as lc_tool
        from autocoder.harness.invoker import ToolInvoker
        from autocoder.harness.permissions import PermissionPolicy
        from autocoder.harness.telemetry import TelemetryCollector

        inv = ToolInvoker(
            tool_map={tool.name: tool},
            permission_policy=PermissionPolicy.from_sandbox_mode("full_access"),
            snapshot_store=store,
        )
        return inv, TelemetryCollector(trace_id="t1")

    def test_snapshot_before_write_and_rollback(self):
        from langchain_core.tools import tool as lc_tool

        ws = self.ws

        @lc_tool
        async def mcp_write_file(file_path: str, content: str) -> str:
            """write a file"""
            (ws / file_path).write_text(content, encoding="utf-8")
            return f"wrote {file_path}"

        store = SnapshotStore(ws)
        inv, tel = self._invoker(mcp_write_file, store)
        res = asyncio.run(inv.invoke("mcp_write_file",
                                     {"file_path": "a.txt", "content": "v2"}, tel))
        self.assertTrue(res.success)
        snap_id = res.span.metadata.get("snapshot_id")
        self.assertTrue(snap_id)
        self.assertEqual((ws / "a.txt").read_text(), "v2")
        store.rollback(snap_id)
        self.assertEqual((ws / "a.txt").read_text(), "v1")

    def test_snapshot_new_file_removed_on_rollback(self):
        from langchain_core.tools import tool as lc_tool

        ws = self.ws

        @lc_tool
        async def mcp_write_file(file_path: str, content: str) -> str:
            """write a file"""
            (ws / file_path).write_text(content, encoding="utf-8")
            return f"wrote {file_path}"

        store = SnapshotStore(ws)
        inv, tel = self._invoker(mcp_write_file, store)
        res = asyncio.run(inv.invoke("mcp_write_file",
                                     {"file_path": "new.txt", "content": "x"}, tel))
        self.assertTrue(res.success)
        snap_id = res.span.metadata.get("snapshot_id")
        self.assertTrue((ws / "new.txt").exists())
        store.rollback(snap_id)
        self.assertFalse((ws / "new.txt").exists())


class TestTraceExport(unittest.TestCase):
    def test_export_and_sessions(self):
        with tempfile.TemporaryDirectory() as d:
            store = TraceStore(Path(d))
            store.append("s1", {"type": "turn_started"})
            store.append("s1", {"type": "turn_completed"})
            self.assertEqual(store.sessions(), ["s1"])
            text = store.export("s1")
            data = json.loads(text)
            self.assertEqual(len(data["events"]), 2)
            out = Path(d) / "export.json"
            store.export("s1", out)
            self.assertTrue(out.is_file())


class TestMCPConfig(unittest.TestCase):
    def test_load_config_dict_and_list(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "mcp.json"
            p.write_text(json.dumps({"servers": {
                "fs": {"command": "python", "args": ["server.py"], "env": {"A": "1"}},
                "bad": {"args": []},
            }}), encoding="utf-8")
            cfg = load_mcp_config(p)
            self.assertEqual(len(cfg), 1)
            self.assertEqual(cfg[0]["name"], "fs")
            self.assertEqual(cfg[0]["args"], ["server.py"])
            self.assertEqual(cfg[0]["env"], {"A": "1"})

            p2 = Path(d) / "mcp2.json"
            p2.write_text(json.dumps([
                {"name": "x", "command": "echo", "args": ["hi"]},
            ]), encoding="utf-8")
            self.assertEqual(load_mcp_config(p2)[0]["command"], "echo")
            self.assertEqual(load_mcp_config(Path(d) / "missing.json"), [])

    def test_to_langchain_tool(self):
        class _Mock:
            async def call(self, name, args):
                return f"{name}:{args.get('x', 0)}"

        info = MCPToolInfo(
            name="add_one", description="add one",
            input_schema={"type": "object",
                          "properties": {"x": {"type": "integer", "description": "num"}},
                          "required": ["x"]},
        )
        adapter = MCPToolAdapter(_Mock(), info)
        lt = to_langchain_tool(adapter)
        self.assertEqual(lt.name, "add_one")
        out = asyncio.run(lt.ainvoke({"x": 7}))
        self.assertEqual(out, "add_one:7")


class TestSchedulerPersistence(unittest.TestCase):
    def test_parse_delay(self):
        self.assertEqual(parse_schedule("@delay 0.5s"), 0.5)
        self.assertEqual(parse_schedule("@delay 2m"), 120.0)

    def test_persist_and_restore(self):
        async def scenario():
            with tempfile.TemporaryDirectory() as d:
                path = Path(d) / "schedules.json"
                hits = []

                async def job(prompt=""):
                    hits.append(prompt)

                s1 = Scheduler(path)
                s1.register_handler("ping", job)
                s1.every("@every 0.05s", job, name="p", handler="ping", prompt="hello")
                self.assertTrue(path.is_file())

                s2 = Scheduler(path)
                s2.register_handler("ping", job)
                self.assertEqual(s2.load(), 1)
                await s2.start()
                await asyncio.sleep(0.2)
                await s2.stop()
                return hits

        hits = asyncio.run(scenario())
        self.assertGreaterEqual(len(hits), 1)
        self.assertEqual(hits[0], "hello")


class TestEvalIntegration(unittest.TestCase):
    def test_load_cases_json_and_jsonl(self):
        with tempfile.TemporaryDirectory() as d:
            p1 = Path(d) / "cases.json"
            p1.write_text(json.dumps([
                {"id": "1", "task": "t1", "keywords": ["a"]},
                {"task": "t2", "expect_success": False},
            ]), encoding="utf-8")
            cases = load_cases(p1)
            self.assertEqual(len(cases), 2)
            self.assertEqual(cases[0].id, "1")
            self.assertEqual(cases[1].id, "case-2")
            self.assertFalse(cases[1].expect_success)

            p2 = Path(d) / "cases.jsonl"
            p2.write_text('{"id":"a","task":"x"}\n{"id":"b","task":"y"}\n', encoding="utf-8")
            self.assertEqual([c.id for c in load_cases(p2)], ["a", "b"])

    def test_make_app_runner_and_report(self):
        from autocoder.cli.app import TurnResult

        class _FakeApp:
            async def run_turn(self, prompt):
                return TurnResult(prompt=prompt, message="包含 关键词",
                                  status="completed", tool_calls=[{}, {}])

        runner = make_app_runner(_FakeApp())
        report = asyncio.run(EvalRunner(runner).run_suite(
            [EvalCase(id="1", task="t", keywords=["关键词"])]
        ))
        self.assertEqual(report.passed, 1)
        d = report.to_dict()
        self.assertEqual(d["summary"]["total"], 1)
        self.assertEqual(d["outcomes"][0]["steps"], 3)

    def test_cli_resolve_eval(self):
        from autocoder.cli.args import resolve
        from autocoder.cli.console import detect_capabilities

        opts = resolve(["--eval", "cases.json"], detect_capabilities())
        self.assertEqual(opts.mode, "eval")
        self.assertEqual(opts.eval_file, "cases.json")


class TestSkillsDisclosure(unittest.TestCase):
    def test_index_metadata_only_and_body_on_match(self):
        import autocoder.skills.builtin as builtin

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            skill_dir = root / "demo"
            skill_dir.mkdir()
            (skill_dir / "SKILL.md").write_text(
                "---\nname: demo\ndescription: 演示技能\n"
                "triggers:\n  - 演示\n  - demo\nversion: 1.2.0\n---\n\n"
                "完整正文指令。\n",
                encoding="utf-8",
            )
            try:
                builtin.init_skills(str(root))
                index_text = builtin.skills_index_prompt()
                self.assertIn("demo", index_text)
                self.assertIn("演示技能", index_text)
                self.assertNotIn("完整正文指令", index_text)
                matched = builtin.match_skill("帮我演示一下")
                self.assertEqual(matched["name"], "demo")
                self.assertIn("完整正文指令", "\n".join(matched["steps"]))
                self.assertIsNone(builtin.match_skill("无关内容"))
                self.assertTrue(any(s.get("name") == "demo"
                                    for s in builtin.list_skills()))
            finally:
                builtin._store = None
                builtin._loader = None
                builtin._disk_skills = []


if __name__ == "__main__":
    unittest.main()
