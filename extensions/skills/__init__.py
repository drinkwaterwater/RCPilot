"""extensions.skills — Skill 集合：导入本包即自动扫描子目录并注册全部 Skill。"""
from __future__ import annotations

from pathlib import Path

from agent.harness.skills import SkillMeta, load_skill_file, register_skill


def _discover() -> None:
    """遍历本包目录下的所有 Skill 子目录，解析 SKILL.md 并注册。"""
    root: Path = Path(__file__).parent
    for sub in sorted(root.iterdir()):
        if not sub.is_dir() or sub.name.startswith("_"):
            continue
        skill_file: Path = sub / "SKILL.md"
        if not skill_file.is_file():
            continue
        meta: SkillMeta | None = load_skill_file(skill_file)
        if meta is not None:
            register_skill(meta)


_discover()
