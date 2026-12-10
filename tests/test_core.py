"""Phase 1 内核接口单元测试。"""
from __future__ import annotations

import asyncio
import unittest

from autocoder.core.budget import Budget
from autocoder.core.loop import LoopPolicy, LoopState
from autocoder.core.providers import Completion, FailoverProvider, LangChainProvider
from autocoder.core.tools import (
    ToolContext, ToolErrorKind, ToolRegistry, ToolResult, ToolSpec,
)


class _EchoTool:
    def __init__(self, name="echo", tags=None, fail=False):
        self._spec = ToolSpec(name=name, description="echo", params=[
            {"name": "text", "type": "string", "required": True},
        ], tags=tags or [])
        self._fail = fail

    @property
    def spec(self) -> ToolSpec:
        return self._spec

    async def run(self, args, ctx: ToolContext) -> ToolResult:
        if self._fail:
            return ToolResult.fail("boom", ToolErrorKind.EXECUTION)
        return ToolResult.ok(args.get("text", ""), data={"len": len(args.get("text", ""))})


class TestTools(unittest.TestCase):
    def test_register_get_names(self):
        reg = ToolRegistry()
        reg.register(_EchoTool("a"))
        reg.register(_EchoTool("b", tags=["read"]))
        self.assertTrue(reg.has("a"))
        self.assertEqual(reg.get("a").spec.name, "a")
        self.assertEqual(reg.names(), ["a", "b"])
        self.assertEqual(len(reg), 2)

    def test_filter_by_names_and_tags(self):
        reg = ToolRegistry()
        reg.register(_EchoTool("a"))
        reg.register(_EchoTool("b", tags=["read"]))
        reg.register(_EchoTool("c", tags=["write"]))
        self.assertEqual([t.spec.name for t in reg.filter(names=["a", "c"])], ["a", "c"])
        self.assertEqual([t.spec.name for t in reg.filter(tags=["read"])], ["b"])

    def test_unregister(self):
        reg = ToolRegistry()
        reg.register(_EchoTool("a"))
        reg.unregister("a")
        self.assertFalse(reg.has("a"))

    def test_tool_run_ok_and_fail(self):
        ok = asyncio.run(_EchoTool().run({"text": "hi"}, ToolContext()))
        self.assertTrue(ok.success)
        self.assertEqual(ok.content, "hi")
        bad = asyncio.run(_EchoTool(fail=True).run({}, ToolContext()))
        self.assertFalse(bad.success)
        self.assertEqual(bad.error_kind, ToolErrorKind.EXECUTION.value)


class _FakeProvider:
    def __init__(self, model, content="", fail=False):
        self.model = model
        self._content = content
        self._fail = fail
        self.calls = 0

    async def ainvoke(self, messages, **kwargs):
        self.calls += 1
        if self._fail:
            raise RuntimeError("provider down")
        return Completion(content=self._content, input_tokens=3, output_tokens=2,
                          model=self.model)


class TestProviders(unittest.TestCase):
    def test_failover_switches_on_error(self):
        p1 = _FakeProvider("m1", fail=True)
        p2 = _FakeProvider("m2", content="ok")
        fo = FailoverProvider([p1, p2])
        res = asyncio.run(fo.ainvoke([{"role": "user", "content": "hi"}]))
        self.assertEqual(res.content, "ok")
        self.assertEqual(p1.calls, 1)
        self.assertEqual(p2.calls, 1)

    def test_failover_raises_last(self):
        fo = FailoverProvider([_FakeProvider("m1", fail=True), _FakeProvider("m2", fail=True)])
        with self.assertRaises(RuntimeError):
            asyncio.run(fo.ainvoke([]))

    def test_langchain_adapter(self):
        class _Msg:
            content = "hello"
            usage_metadata = {"input_tokens": 5, "output_tokens": 7}

        class _Llm:
            model_name = "x"
            async def ainvoke(self, messages, **kw):
                return _Msg()

        comp = asyncio.run(LangChainProvider(_Llm()).ainvoke([]))
        self.assertEqual(comp.content, "hello")
        self.assertEqual((comp.input_tokens, comp.output_tokens), (5, 7))


class TestAdapters(unittest.TestCase):
    def test_langchain_tool_adapter(self):
        from langchain_core.tools import tool
        from autocoder.core.adapters import LangChainToolAdapter

        @tool
        def add(a: int, b: int) -> int:
            """Add two numbers."""
            return a + b

        adapter = LangChainToolAdapter(add)
        self.assertEqual(adapter.spec.name, "add")
        self.assertIn("a", adapter.spec.param_names())
        self.assertIn("a", adapter.spec.required_params())
        res = asyncio.run(adapter.run({"a": 1, "b": 2}, ToolContext()))
        self.assertTrue(res.success)
        self.assertEqual(res.content, "3")

    def test_build_registry(self):
        from autocoder.core.adapters import build_registry
        reg = build_registry([_EchoTool("x"), _EchoTool("y")])
        self.assertEqual(reg.names(), ["x", "y"])

    def test_build_registry_from_langchain(self):
        from langchain_core.tools import tool
        from autocoder.core.adapters import build_registry

        @tool
        def mul(a: int, b: int) -> int:
            """Multiply."""
            return a * b

        reg = build_registry([mul])
        self.assertTrue(reg.has("mul"))
        self.assertEqual(len(reg.specs()), 1)


class TestBudgetAndPolicy(unittest.TestCase):
    def test_budget_limits(self):
        b = Budget(max_steps=3, max_total_tokens=100)
        self.assertIsNone(b.exhausted(steps=2, input_tokens=10, output_tokens=10))
        self.assertIsNotNone(b.exhausted(steps=3))
        self.assertIsNotNone(b.exhausted(steps=0, input_tokens=60, output_tokens=60))

    def test_loop_policy(self):
        p = LoopPolicy(max_steps=2, max_tool_calls=1)
        self.assertIsNone(p.exhausted(LoopState(step=1, tool_calls=0)))
        self.assertIsNotNone(p.exhausted(LoopState(step=2, tool_calls=0)))
        self.assertIsNotNone(p.exhausted(LoopState(step=0, tool_calls=1)))

    def test_loop_state_dict(self):
        s = LoopState()
        d = s.to_dict()
        self.assertEqual(d["status"], "running")
        self.assertIn("turn_id", d)


if __name__ == "__main__":
    unittest.main()
