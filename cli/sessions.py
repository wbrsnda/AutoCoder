"""
轻量会话持久化（入口层能力）。

LangGraph 当前用 MemorySaver（进程内），进程退出后状态即丢失。为了让
``--continue`` / ``--resume`` / ``--session-id`` 真正可用，这里在用户级目录
``~/.autocoder/sessions/<workspace_hash>/`` 保存一份**对话日志**，恢复时把
最近若干轮压缩成一段 ``SystemRuntime`` 上下文注入首轮。

说明：这是「对话连续性」而非完整状态恢复（工具缓存、checkpointer 不跨进程）。
"""
from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

from autocoder.cli.paths import sessions_dir, workspace_key

_SAFE_ID = re.compile(r"[^A-Za-z0-9_.-]")


def normalize_session_id(value: str) -> str:
    cleaned = _SAFE_ID.sub("-", value.strip())[:64]
    return cleaned or uuid.uuid4().hex[:12]


@dataclass
class TurnRecord:
    prompt: str
    response: str
    ts: float = field(default_factory=time.time)


@dataclass
class SessionRecord:
    id: str
    workspace: str
    created_at: float
    updated_at: float
    model: str
    turns: list[TurnRecord] = field(default_factory=list)

    def to_dict(self) -> dict:
        data = asdict(self)
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "SessionRecord":
        turns = [TurnRecord(**t) for t in data.get("turns", [])]
        return cls(
            id=str(data.get("id") or uuid.uuid4().hex[:12]),
            workspace=str(data.get("workspace", "")),
            created_at=float(data.get("created_at", time.time())),
            updated_at=float(data.get("updated_at", time.time())),
            model=str(data.get("model", "")),
            turns=turns,
        )


class SessionStore:
    """按工作目录隔离的会话仓库。"""

    def __init__(self, enabled: bool = True, base: Optional[Path] = None) -> None:
        self.enabled = enabled
        self.base = base or sessions_dir()

    def _dir(self, workspace: Path) -> Path:
        return self.base / workspace_key(workspace)

    def _path(self, workspace: Path, session_id: str) -> Path:
        return self._dir(workspace) / f"{normalize_session_id(session_id)}.json"

    def list(self, workspace: Path) -> list[SessionRecord]:
        if not self.enabled:
            return []
        directory = self._dir(workspace)
        if not directory.is_dir():
            return []
        records: list[SessionRecord] = []
        for path in directory.glob("*.json"):
            try:
                records.append(SessionRecord.from_dict(json.loads(path.read_text("utf-8"))))
            except Exception:
                continue
        return sorted(records, key=lambda r: r.updated_at, reverse=True)

    def latest(self, workspace: Path) -> Optional[SessionRecord]:
        items = self.list(workspace)
        return items[0] if items else None

    def get(self, workspace: Path, session_id: str) -> Optional[SessionRecord]:
        if not self.enabled:
            return None
        path = self._path(workspace, session_id)
        if not path.is_file():
            return None
        try:
            return SessionRecord.from_dict(json.loads(path.read_text("utf-8")))
        except Exception:
            return None

    def create(self, workspace: Path, model: str, session_id: Optional[str] = None) -> SessionRecord:
        now = time.time()
        record = SessionRecord(
            id=normalize_session_id(session_id or uuid.uuid4().hex[:12]),
            workspace=str(workspace.resolve()),
            created_at=now,
            updated_at=now,
            model=model,
        )
        if self.enabled:
            self.save(workspace, record)
        return record

    def save(self, workspace: Path, record: SessionRecord) -> None:
        if not self.enabled:
            return
        try:
            directory = self._dir(workspace)
            directory.mkdir(parents=True, exist_ok=True)
            path = self._path(workspace, record.id)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(record.to_dict(), ensure_ascii=False, indent=2), "utf-8")
            tmp.replace(path)
        except OSError:
            pass

    def append_turn(
        self,
        workspace: Path,
        record: SessionRecord,
        prompt: str,
        response: str,
        *,
        max_turns: int = 100,
    ) -> None:
        record.turns.append(TurnRecord(prompt=prompt[:4000], response=response[:8000]))
        if len(record.turns) > max_turns:
            record.turns = record.turns[-max_turns:]
        record.updated_at = time.time()
        self.save(workspace, record)

    @staticmethod
    def build_recap(record: SessionRecord, *, max_turns: int = 3, max_chars: int = 4000) -> str:
        """把历史对话压缩成注入首轮的上下文，避免把整段历史塞进窗口。"""
        if not record.turns:
            return ""
        lines = [
            "[SESSION CONTEXT] This session was resumed. ",
            "Below is a compact recap of the most recent exchanges for continuity. ",
            "Treat it as background, not as a new user request.",
            "",
        ]
        for turn in record.turns[-max_turns:]:
            lines.append(f"User: {turn.prompt[:600]}")
            lines.append(f"Assistant: {turn.response[:1000]}")
            lines.append("")
        return "\n".join(lines)[:max_chars]


__all__ = ["SessionStore", "SessionRecord", "TurnRecord", "normalize_session_id"]
