"""Phase 4：评测 Harness + Skills 渐进披露。"""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from autocoder.store.eval import EvalCase, EvalRunner
from autocoder.store.skills import SkillStore


class TestEval(unittest.TestCase):
    def test_suite_success(self):
        async def runner(case):
            return {"status": "completed", "output": "创建了 index.html",
                    "steps": 2, "error": None}

        cases = [EvalCase(id="1", task="t", keywords=["index.html"])]
        report = asyncio.run(EvalRunner(runner).run_suite(cases))
        self.assertEqual(report.passed, 1)
        self.assertEqual(report.success_rate, 1.0)
        self.assertEqual(report.summary()["avg_steps"], 2.0)

    def test_keyword_miss_fails(self):
        async def runner(case):
            return {"status": "completed", "output": "没按要求做", "steps": 1}

        cases = [EvalCase(id="1", task="t", keywords=["必须出现的词"])]
        report = asyncio.run(EvalRunner(runner).run_suite(cases))
        self.assertEqual(report.passed, 0)

    def test_failure_case(self):
        async def runner(case):
            return {"status": "failed", "output": "", "error": "boom"}

        cases = [EvalCase(id="1", task="t")]
        report = asyncio.run(EvalRunner(runner).run_suite(cases))
        self.assertEqual(report.failed, 1)
        self.assertEqual(report.outcomes[0].error, "boom")

    def test_expect_failure_inverts(self):
        async def runner(case):
            return {"status": "failed", "output": "", "error": "x"}

        cases = [EvalCase(id="1", task="t", expect_success=False)]
        report = asyncio.run(EvalRunner(runner).run_suite(cases))
        self.assertEqual(report.passed, 1)


class TestSkills(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        d = root / "demo"
        d.mkdir()
        (d / "SKILL.md").write_text(
            "---\nname: demo\ndescription: 演示技能\n"
            "triggers:\n  - 演示\n  - demo\nversion: 1.2.0\n---\n\n"
            "# 正文\n这是完整指令。\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_index_and_body(self):
        store = SkillStore(self.tmp.name)
        idx = store.index()
        self.assertEqual(len(idx), 1)
        self.assertEqual(idx[0].name, "demo")
        self.assertEqual(idx[0].version, "1.2.0")
        body = store.load_body("demo")
        self.assertIn("完整指令", body)

    def test_match(self):
        store = SkillStore(self.tmp.name)
        self.assertEqual(store.match("帮我演示一下").name, "demo")
        self.assertIsNone(store.match("无关内容"))


if __name__ == "__main__":
    unittest.main()
