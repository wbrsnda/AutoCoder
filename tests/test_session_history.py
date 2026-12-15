"""会话级逐条消息持久化测试（不连接 LLM / 不启动 MCP Server）。"""
from __future__ import annotations

import asyncio
import io
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from autocoder.cli.app import AutoCoderApp
from autocoder.cli.args import Options
from autocoder.cli.console import Console, detect_capabilities
from autocoder.cli.sessions import MessageRecord, SessionRecord, SessionStore


class _Event:
    def __init__(self, type_, payload=None, turn_id="turn-1"):
        self.type = type_
        self.payload = payload or {}
        self.turn_id = turn_id


class _StubEngine:
    def __init__(self, events=None):
        self.events = events
        self._session_ctx = SimpleNamespace(injected_messages=[])

    async def stream_turn(self, prompt, thread_id="main_session"):
        events = self.events or [
            _Event("turn_started", {"user_input": prompt}),
            _Event("agent_message", {"role": "coder", "content": "中间产物"}),
            _Event("agent_message", {"role": "architect", "content": "最终回答"}),
            _Event("tool_call_finished", {
                "tool_name": "mcp_list_dir", "args": {"directory": "."},
                "content": "hello.py", "success": True, "duration_ms": 12.5,
            }),
            _Event("turn_completed", {"summary": "最终回答"}),
        ]
        for ev in events:
            yield ev

    def get_state(self):
        return {"token": {"api_calls": 1}}

    async def interrupt(self):
        return None


def _console():
    return Console(detect_capabilities(no_color=True, ascii_only=True),
                   out=io.StringIO(), err=io.StringIO())


class TestSessionMessageStore(unittest.TestCase):
    def test_append_message_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(base=Path(tmp))
            ws = Path(tmp) / "ws"
            rec = store.create(ws, "m", "s1", title="标题")
            store.append_message(ws, rec, "user", "你好")
            store.append_message(ws, rec, "architect", "你好！")
            store.append_message(ws, rec, "tool", "ok", name="mcp_list_dir",
                                 args={"directory": "."}, duration_ms=3.0)
            loaded = store.get(ws, "s1")
            self.assertEqual(loaded.title, "标题")
            self.assertEqual([m.role for m in loaded.messages],
                             ["user", "architect", "tool"])
            self.assertEqual(loaded.messages[2].name, "mcp_list_dir")
            self.assertEqual(loaded.messages[2].args, {"directory": "."})

            store.update_title(ws, "s1", "新标题")
            self.assertEqual(store.get(ws, "s1").title, "新标题")
            self.assertTrue(store.delete(ws, "s1"))
            self.assertIsNone(store.get(ws, "s1"))

    def test_legacy_turns_migrate_to_messages(self):
        legacy = {
            "id": "old", "workspace": "/tmp/ws",
            "created_at": 1.0, "updated_at": 2.0, "model": "m",
            "turns": [{"prompt": "旧问题", "response": "旧回答", "ts": 1.5}],
        }
        rec = SessionRecord.from_dict(legacy)
        self.assertEqual([m.role for m in rec.messages], ["user", "architect"])
        self.assertEqual(rec.messages[0].content, "旧问题")
        self.assertIn("旧问题", SessionStore.build_recap(rec))

    def test_recap_falls_back_to_messages(self):
        rec = SessionRecord.from_dict({
            "id": "x", "workspace": "", "created_at": 1, "updated_at": 1,
            "model": "m", "turns": [],
            "messages": [
                {"role": "user", "content": "第一问"},
                {"role": "architect", "content": "第一答"},
            ],
        })
        recap = SessionStore.build_recap(rec)
        self.assertIn("第一问", recap)
        self.assertIn("第一答", recap)


class TestAppMessagePersistence(unittest.TestCase):
    def _make_app(self, tmp, engine):
        opts = Options(mode="headless", session_id="sess-1")
        app = AutoCoderApp(opts, _console(), detect_capabilities(no_color=True))
        app.workspace = Path(tmp) / "ws"
        app.engine = engine
        app.session_store = SessionStore(base=Path(tmp) / "sessions")
        app.session_record = app.session_store.create(
            app.workspace, "model-x", "sess-1", title="会话"
        )
        return app

    def test_every_message_is_persisted(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self._make_app(tmp, _StubEngine())
            result = asyncio.run(app.run_turn("列出目录"))
            self.assertEqual(result.message, "最终回答")

            loaded = app.session_store.get(app.workspace, "sess-1")
            roles = [m.role for m in loaded.messages]
            self.assertEqual(roles, ["user", "coder", "architect", "tool"])
            self.assertEqual(loaded.messages[0].content, "列出目录")
            self.assertEqual(loaded.messages[3].name, "mcp_list_dir")
            self.assertEqual(loaded.messages[3].content, "hello.py")
            self.assertEqual(loaded.messages[3].args, {"directory": "."})
            # turns 兼容字段仍保留
            self.assertEqual(len(loaded.turns), 1)

    def test_multiple_turns_append_not_replace(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = self._make_app(tmp, _StubEngine())
            asyncio.run(app.run_turn("第一轮"))
            asyncio.run(app.run_turn("第二轮"))
            loaded = app.session_store.get(app.workspace, "sess-1")
            users = [m.content for m in loaded.messages if m.role == "user"]
            self.assertEqual(users, ["第一轮", "第二轮"])
            self.assertEqual(len(app.session_messages()), len(loaded.messages))

    def test_aborted_turn_still_saves_user_and_system(self):
        events = [
            _Event("turn_started", {"user_input": "会被中断"}),
            _Event("turn_aborted", {"reason": "user"}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            app = self._make_app(tmp, _StubEngine(events))
            asyncio.run(app.run_turn("会被中断"))
            loaded = app.session_store.get(app.workspace, "sess-1")
            self.assertEqual([m.role for m in loaded.messages], ["user", "system"])
            self.assertIn("中断", loaded.messages[1].content)


if __name__ == "__main__":
    unittest.main(verbosity=2)
