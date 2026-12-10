"""AgentRuntime 门面测试。"""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from autocoder.runtime.runtime import AgentRuntime


class _Ev:
    def __init__(self, type, payload=None):
        self.type = type
        self.payload = payload or {}
        self.turn_id = "t1"
        self.ts = 0.0


class _FakeEngine:
    def __init__(self, events):
        self._events = events

    async def stream_turn(self, prompt, thread_id="main_session"):
        for e in self._events:
            yield e


class TestRuntime(unittest.TestCase):
    def test_run_turn_collects(self):
        events = [
            _Ev("turn_started", {"user_input": "x"}),
            _Ev("agent_message", {"role": "architect", "content": "计划"}),
            _Ev("tool_call_finished", {"tool_name": "mcp_write_file",
                                       "args": {"file_path": "a"},
                                       "content": "ok", "success": True,
                                       "duration_ms": 5}),
            _Ev("turn_completed", {"summary": "完成"}),
        ]
        rt = AgentRuntime(_FakeEngine(events))
        res = asyncio.run(rt.run_turn("x"))
        self.assertEqual(res.status, "completed")
        self.assertEqual(res.message, "计划")
        self.assertEqual(res.tool_calls, 1)
        self.assertEqual(len(res.trace), 1)
        self.assertEqual(res.trace[0].tool_name, "mcp_write_file")

    def test_run_turn_error(self):
        events = [_Ev("error", {"message": "boom"})]
        rt = AgentRuntime(_FakeEngine(events))
        res = asyncio.run(rt.run_turn("x"))
        self.assertEqual(res.status, "failed")
        self.assertEqual(res.error, "boom")

    def test_trace_persisted(self):
        with tempfile.TemporaryDirectory() as d:
            from autocoder.store.trace import TraceStore
            store = TraceStore(Path(d))
            events = [_Ev("turn_started", {}), _Ev("turn_completed", {"summary": "ok"})]
            rt = AgentRuntime(_FakeEngine(events), trace=store)
            asyncio.run(rt.run_turn("x", thread_id="s1"))
            self.assertEqual(len(store.read("s1")), 2)

    def test_on_event_called(self):
        seen = []
        events = [_Ev("turn_started", {})]
        rt = AgentRuntime(_FakeEngine(events))
        asyncio.run(rt.run_turn("x", on_event=lambda e: seen.append(e.type)))
        self.assertEqual(seen, ["turn_started"])


if __name__ == "__main__":
    unittest.main()
