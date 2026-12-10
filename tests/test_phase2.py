"""Phase 2：Policy/Approval、快照回滚、轨迹回放/Fork。"""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from autocoder.core.policy import Decision, PolicyEngine, PolicyRule
from autocoder.core.snapshot import SnapshotStore
from autocoder.store.trace import TraceStore


class TestPolicy(unittest.TestCase):
    def test_allow_by_default(self):
        eng = PolicyEngine([])
        d = asyncio.run(eng.check("mcp_read_file", {}))
        self.assertTrue(d.allowed)

    def test_deny_rule(self):
        eng = PolicyEngine([PolicyRule(
            name="no-rm", level=Decision.DENY, tool="mcp_execute_bash",
            conditions=[{"field": "command", "operator": "regex_match",
                         "pattern": r"rm\s+-rf"}],
            message="危险",
        )])
        d = asyncio.run(eng.check("mcp_execute_bash", {"command": "rm -rf /"}))
        self.assertEqual(d.decision, Decision.DENY)
        self.assertEqual(d.rule, "no-rm")

    def test_deny_only_matches_condition(self):
        eng = PolicyEngine([PolicyRule(
            name="no-rm", level=Decision.DENY, tool="mcp_execute_bash",
            conditions=[{"field": "command", "operator": "regex_match",
                         "pattern": r"rm\s+-rf"}],
        )])
        d = asyncio.run(eng.check("mcp_execute_bash", {"command": "ls"}))
        self.assertTrue(d.allowed)

    def test_confirm_without_callback_fails_closed(self):
        eng = PolicyEngine([PolicyRule(
            name="confirm-del", level=Decision.CONFIRM, tool="mcp_delete_file")])
        d = asyncio.run(eng.check("mcp_delete_file", {"file_path": "x"}))
        self.assertEqual(d.decision, Decision.DENY)

    def test_confirm_with_callback_allow(self):
        async def approve(req):
            return True
        eng = PolicyEngine(
            [PolicyRule(name="confirm-del", level=Decision.CONFIRM,
                        tool="mcp_delete_file")],
            approval_callback=approve,
        )
        d = asyncio.run(eng.check("mcp_delete_file", {"file_path": "x"}))
        self.assertTrue(d.allowed)

    def test_confirm_with_callback_deny(self):
        async def deny(req):
            return False
        eng = PolicyEngine(
            [PolicyRule(name="confirm-del", level=Decision.CONFIRM,
                        tool="mcp_delete_file")],
            approval_callback=deny,
        )
        d = asyncio.run(eng.check("mcp_delete_file", {"file_path": "x"}))
        self.assertEqual(d.decision, Decision.DENY)


class TestSnapshot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self.tmp.name)
        (self.ws / "a.txt").write_text("v1")
        (self.ws / "sub").mkdir()
        (self.ws / "sub" / "b.txt").write_text("b1")

    def tearDown(self):
        self.tmp.cleanup()

    def test_snapshot_and_rollback(self):
        store = SnapshotStore(self.ws)
        sid = store.snapshot(["a.txt", "sub/b.txt"], label="before")
        (self.ws / "a.txt").write_text("v2")
        (self.ws / "sub" / "b.txt").write_text("b2")
        restored = store.rollback(sid)
        self.assertIn("a.txt", restored)
        self.assertEqual((self.ws / "a.txt").read_text(), "v1")
        self.assertEqual((self.ws / "sub" / "b.txt").read_text(), "b1")

    def test_list_and_delete(self):
        store = SnapshotStore(self.ws)
        sid = store.snapshot(["a.txt"])
        self.assertEqual(len(store.list()), 1)
        store.delete(sid)
        self.assertEqual(len(store.list()), 0)

    def test_rollback_missing(self):
        store = SnapshotStore(self.ws)
        with self.assertRaises(KeyError):
            store.rollback("nope")


class TestTrace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = TraceStore(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_append_read_seq(self):
        self.store.append("s1", {"type": "turn_started"})
        self.store.append("s1", {"type": "agent_message"})
        evs = self.store.read("s1")
        self.assertEqual([e["type"] for e in evs], ["turn_started", "agent_message"])
        self.assertEqual([e["seq"] for e in evs], [0, 1])

    def test_replay(self):
        self.store.append("s1", {"type": "a"})
        self.store.append("s1", {"type": "b"})
        self.assertEqual([e["type"] for e in self.store.replay("s1")], ["a", "b"])

    def test_fork(self):
        for i in range(4):
            self.store.append("s1", {"type": f"e{i}"})
        n = self.store.fork("s1", "s2", up_to_seq=2)
        self.assertEqual(n, 3)
        self.assertEqual(len(self.store.read("s2")), 3)

    def test_stats(self):
        self.store.append("s1", {"type": "a"})
        self.store.append("s1", {"type": "a"})
        st = self.store.stats("s1")
        self.assertEqual(st["events"], 2)
        self.assertEqual(st["by_type"]["a"], 2)


if __name__ == "__main__":
    unittest.main()
