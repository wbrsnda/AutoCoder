"""Phase 3：调度器 + 子 Agent 并行编排。"""
from __future__ import annotations

import asyncio
import unittest

from autocoder.agents.subagent import SubagentResult, SubagentRunner, SubagentSpec
from autocoder.core.providers import Completion
from autocoder.store.schedule import Scheduler, parse_schedule


class TestSchedule(unittest.TestCase):
    def test_parse_every(self):
        self.assertEqual(parse_schedule("@every 30s"), 30.0)
        self.assertEqual(parse_schedule("@every 5m"), 300.0)

    def test_parse_cron(self):
        self.assertEqual(parse_schedule("*/5 * * * *"), 300.0)

    def test_parse_invalid(self):
        with self.assertRaises(ValueError):
            parse_schedule("not-a-spec")

    def test_once_fires(self):
        async def scenario():
            sched = Scheduler()
            hits = []

            async def job():
                hits.append(1)

            sched.once(0.05, job)
            await sched.start()
            await asyncio.sleep(0.25)
            await sched.stop()
            return hits

        hits = asyncio.run(scenario())
        self.assertGreaterEqual(len(hits), 1)

    def test_interval_fires(self):
        async def scenario():
            sched = Scheduler()
            hits = []

            async def job():
                hits.append(1)

            sched.every("@every 0.05s", job)
            await sched.start()
            await asyncio.sleep(0.2)
            await sched.stop()
            return hits

        hits = asyncio.run(scenario())
        self.assertGreaterEqual(len(hits), 1)


class _FakeProvider:
    def __init__(self, name_responses=None):
        self.model = "fake"
        self._responses = name_responses or {}
        self.calls = 0

    async def ainvoke(self, messages, **kwargs):
        self.calls += 1
        # 从 system prompt 里找角色名
        role = "a"
        for m in messages:
            c = getattr(m, "content", "")
            if "ALPHA" in c:
                role = "ALPHA"
            elif "BETA" in c:
                role = "BETA"
        return Completion(content=self._responses.get(role, "ok"),
                          input_tokens=1, output_tokens=1)


class TestSubagent(unittest.TestCase):
    def test_run_ok(self):
        runner = SubagentRunner(_FakeProvider({"ALPHA": "done"}))
        spec = SubagentSpec(name="explore", role_prompt="You are ALPHA")
        res = asyncio.run(runner.run(spec, "do it"))
        self.assertTrue(res.ok)
        self.assertEqual(res.output, "done")
        self.assertEqual(res.status, "completed")

    def test_run_parallel(self):
        runner = SubagentRunner(_FakeProvider({"ALPHA": "a", "BETA": "b"}))
        jobs = [
            (SubagentSpec(name="x", role_prompt="You are ALPHA"), "t1", None),
            (SubagentSpec(name="y", role_prompt="You are BETA"), "t2", None),
        ]
        results = asyncio.run(runner.run_parallel(jobs))
        self.assertEqual(len(results), 2)
        self.assertTrue(all(r.ok for r in results))
        self.assertEqual({r.name for r in results}, {"x", "y"})

    def test_run_timeout(self):
        class _Slow:
            model = "slow"

            async def ainvoke(self, messages, **kwargs):
                await asyncio.sleep(1)
                return Completion(content="x")

        runner = SubagentRunner(_Slow(), timeout_s=0.05)
        res = asyncio.run(runner.run(SubagentSpec(name="s", role_prompt="r"), "t"))
        self.assertEqual(res.status, "failed")
        self.assertIn("超时", res.error)


if __name__ == "__main__":
    unittest.main()
