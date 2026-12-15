"""快照与回滚。

在关键修改前对一组文件打快照（内容拷贝到 `.autocoder/snapshots/<id>/`），
出错时可一键回滚。纯文件实现，不依赖 git，适用于任意工作区。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


@dataclass
class Snapshot:
    id: str
    label: str
    created_at: float
    workspace: str
    files: Dict[str, str] = field(default_factory=dict)   # rel_path -> sha1
    missing: List[str] = field(default_factory=list)      # 快照时尚不存在的路径

    def to_dict(self) -> dict:
        return {"id": self.id, "label": self.label, "created_at": self.created_at,
                "workspace": self.workspace, "files": self.files,
                "missing": self.missing}


class SnapshotStore:
    def __init__(self, workspace: Path, root: Optional[Path] = None):
        self.workspace = Path(workspace)
        self.root = Path(root) if root else self.workspace / ".autocoder" / "snapshots"

    def _snap_dir(self, sid: str) -> Path:
        return self.root / sid

    def _index(self) -> Path:
        return self.root / "index.json"

    def _load_index(self) -> Dict[str, dict]:
        if self._index().is_file():
            try:
                return json.loads(self._index().read_text("utf-8"))
            except (OSError, json.JSONDecodeError):
                return {}
        return {}

    def _save_index(self, index: Dict[str, dict]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self._index().write_text(json.dumps(index, ensure_ascii=False, indent=2), "utf-8")

    def snapshot(self, paths: List[str], label: str = "") -> str:
        """对给定相对路径文件打快照，返回快照 id。"""
        sid = f"snap-{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 100000}"
        dest = self._snap_dir(sid)
        dest.mkdir(parents=True, exist_ok=True)
        files: Dict[str, str] = {}
        missing: List[str] = []
        for rel in paths:
            src = (self.workspace / rel).resolve()
            try:
                src.relative_to(self.workspace.resolve())
            except ValueError:
                continue
            rel_norm = rel.replace("\\", "/")
            if not src.is_file():
                if rel_norm not in missing:
                    missing.append(rel_norm)
                continue
            data = src.read_bytes()
            sha = hashlib.sha1(data).hexdigest()
            (dest / sha).write_bytes(data)
            files[rel_norm] = sha
        snap = Snapshot(id=sid, label=label, created_at=time.time(),
                        workspace=str(self.workspace), files=files,
                        missing=missing)
        index = self._load_index()
        index[sid] = snap.to_dict()
        self._save_index(index)
        return sid

    def list(self) -> List[dict]:
        return sorted(self._load_index().values(), key=lambda x: x["created_at"], reverse=True)

    def rollback(self, sid: str) -> List[str]:
        """把快照中的文件写回工作区，返回恢复的文件列表。"""
        index = self._load_index()
        entry = index.get(sid)
        if not entry:
            raise KeyError(f"快照不存在: {sid}")
        dest = self._snap_dir(sid)
        restored: List[str] = []
        for rel, sha in entry.get("files", {}).items():
            blob = dest / sha
            if not blob.is_file():
                continue
            target = (self.workspace / rel).resolve()
            try:
                target.relative_to(self.workspace.resolve())
            except ValueError:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(blob, target)
            restored.append(rel)
        # 快照时尚不存在的文件 → 回滚时删除新建的文件
        for rel in entry.get("missing", []) or []:
            target = (self.workspace / rel).resolve()
            try:
                target.relative_to(self.workspace.resolve())
            except ValueError:
                continue
            if target.is_file():
                try:
                    target.unlink()
                    restored.append(f"-{rel}")
                except OSError:
                    pass
        return restored

    def delete(self, sid: str) -> None:
        index = self._load_index()
        if sid in index:
            shutil.rmtree(self._snap_dir(sid), ignore_errors=True)
            del index[sid]
            self._save_index(index)
