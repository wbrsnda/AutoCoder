"""结构化轨迹存储：落盘、回放、Fork。

每个会话一个 JSONL 文件（`.autocoder/traces/<session>.jsonl`），
每行一个事件 dict。支持：
- replay：顺序产出事件
- fork：从指定 step 复制出新会话轨迹（用于「状态分叉」对比）
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Dict, Iterator, List, Optional


class TraceStore:
    def __init__(self, root: Path):
        self.root = Path(root)

    def _file(self, session_id: str) -> Path:
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in session_id)
        return self.root / f"{safe}.jsonl"

    def append(self, session_id: str, event: Dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        record = {"seq": self._next_seq(session_id), "ts": time.time(), **event}
        with self._file(session_id).open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")

    def _next_seq(self, session_id: str) -> int:
        n = 0
        f = self._file(session_id)
        if f.is_file():
            with f.open("r", encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        n += 1
        return n

    def read(self, session_id: str) -> List[dict]:
        f = self._file(session_id)
        if not f.is_file():
            return []
        out = []
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return out

    def replay(self, session_id: str) -> Iterator[dict]:
        yield from self.read(session_id)

    def fork(self, session_id: str, new_session_id: str,
             up_to_seq: Optional[int] = None) -> int:
        """复制轨迹到新会话（可截断到某一步），返回复制条数。"""
        events = self.read(session_id)
        if up_to_seq is not None:
            events = [e for e in events if e.get("seq", 0) <= up_to_seq]
        self.root.mkdir(parents=True, exist_ok=True)
        target = self._file(new_session_id)
        if target.exists():
            target.unlink()
        n = 0
        with target.open("a", encoding="utf-8") as f:
            for e in events:
                f.write(json.dumps(e, ensure_ascii=False, default=str) + "\n")
                n += 1
        return n

    def stats(self, session_id: str) -> dict:
        events = self.read(session_id)
        types: Dict[str, int] = {}
        for e in events:
            types[e.get("type", "?")] = types.get(e.get("type", "?"), 0) + 1
        return {"session_id": session_id, "events": len(events), "by_type": types}

    def sessions(self) -> List[str]:
        """列出已有轨迹的会话 id。"""
        if not self.root.is_dir():
            return []
        return sorted(p.stem for p in self.root.glob("*.jsonl"))

    def export(self, session_id: str, path: Optional[Path] = None) -> str:
        """导出轨迹为 JSON 文本（可选写入文件），返回导出内容。"""
        payload = {
            "session_id": session_id,
            "exported_at": time.time(),
            "stats": self.stats(session_id),
            "events": self.read(session_id),
        }
        text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
        if path is not None:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        return text
