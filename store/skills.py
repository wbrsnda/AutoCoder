"""Skills 渐进披露：先读元数据索引，命中后再加载完整指令。

复用 `skills/loader.py` 的磁盘解析能力，对外提供两段式接口：
- `index()`：只含 name/description/triggers（省 token）
- `load_body(name)`：命中后才返回完整 SKILL.md 正文
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from autocoder.skills.loader import SkillLoader


@dataclass
class SkillMeta:
    name: str
    description: str
    triggers: List[str]
    version: str = "1.0.0"
    source: str = ""


class SkillStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._loader = SkillLoader(str(self.root))
        self._index: List[dict] = []

    def index(self, refresh: bool = False) -> List[SkillMeta]:
        if self._index and not refresh:
            return self._metas()
        self._index = self._loader.load_all()
        return self._metas()

    def _metas(self) -> List[SkillMeta]:
        return [SkillMeta(
            name=s["name"], description=s.get("description", ""),
            triggers=s.get("triggers", []), version=s.get("version", "1.0.0"),
            source=s.get("source", ""),
        ) for s in self._index]

    def load_body(self, name: str) -> str:
        for s in self._index:
            if s["name"] == name:
                return s.get("body", "")
        # 未索引则按需加载
        self._index = self._loader.load_all()
        for s in self._index:
            if s["name"] == name:
                return s.get("body", "")
        return ""

    def meta(self, name: str) -> Optional[SkillMeta]:
        for m in self.index():
            if m.name == name:
                return m
        return None

    def index_prompt(self) -> str:
        """把技能元数据索引渲染成紧凑文本（不含正文，供系统提示渐进披露）。"""
        lines = []
        for m in self.index():
            triggers = ", ".join(m.triggers[:6])
            desc = (m.description or "").strip().replace("\n", " ")
            lines.append(f"- {m.name}: {desc}" + (f" [triggers: {triggers}]" if triggers else ""))
        return "\n".join(lines)

    def match(self, text: str) -> Optional[SkillMeta]:
        for m in self.index():
            for t in m.triggers:
                if t and t.lower() in text.lower():
                    return m
        return None
