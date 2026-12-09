"""磁盘技能加载器。扫描 skills/ 目录，解析 YAML frontmatter。"""
import os
import re
import yaml
from pathlib import Path
from typing import Optional


class SkillLoader:
    """扫描磁盘目录，加载 SKILL.md 文件。"""

    def __init__(self, skills_dir: str):
        self.skills_dir = Path(skills_dir)
        self._skills: list[dict] = []

    def load_all(self) -> list[dict]:
        """加载所有技能。"""
        if not self.skills_dir.exists():
            return []

        loaded = []
        for entry in self.skills_dir.iterdir():
            if not entry.is_dir():
                continue
            skill_file = entry / "SKILL.md"
            if not skill_file.exists():
                continue
            try:
                skill = self._parse_skill(skill_file)
                if skill:
                    loaded.append(skill)
            except Exception:
                pass
        self._skills = loaded
        return loaded

    def _parse_skill(self, path: Path) -> Optional[dict]:
        content = path.read_text(encoding="utf-8")
        frontmatter, body = self._split_frontmatter(content)
        if not frontmatter:
            return None

        try:
            meta = yaml.safe_load(frontmatter)
        except Exception:
            return None

        if not isinstance(meta, dict) or "name" not in meta:
            return None

        return {
            "name": meta.get("name", path.parent.name),
            "description": meta.get("description", ""),
            "triggers": meta.get("triggers", []),
            "version": meta.get("version", "1.0.0"),
            "body": body.strip(),
            "source": str(path),
        }

    def _split_frontmatter(self, content: str) -> tuple[str, str]:
        """Split YAML frontmatter from markdown body."""
        content = content.lstrip()
        if not content.startswith("---"):
            return "", content

        end = content.find("---", 3)
        if end == -1:
            return "", content

        frontmatter = content[3:end].strip()
        body = content[end + 3:].strip()
        return frontmatter, body

    def match(self, user_message: str) -> Optional[dict]:
        """根据用户消息匹配技能。"""
        msg_lower = user_message.lower()
        for skill in self._skills:
            for trigger in skill.get("triggers", []):
                if trigger.lower() in msg_lower:
                    return skill
        return None

    @property
    def skills(self) -> list[dict]:
        return self._skills
