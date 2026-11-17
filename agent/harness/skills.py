"""agent.harness.skills — SkillManager：发现并加载 SKILL.md，提供目录文本与按需披露完整定义。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from base.log import get_logger
from agent.state import AgentState

logger = get_logger(__name__)


@dataclass
class SkillMeta:
    """Skill 元数据。

    Attributes:
        name: Skill 唯一标识。
        description: 一句话功能描述，用于目录展示。
        scenarios: 适用场景标签列表。
        path: SKILL.md 文件路径。
    """

    name: str
    description: str
    scenarios: list[str] = field(default_factory=list)
    path: Path = Path()


class SkillManager:
    """Skill 发现与渐进式披露管理器。"""

    _FRONT_MATTER_RE: re.Pattern[str] = re.compile(
        r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*\r?\n?",
        re.DOTALL,
    )

    def __init__(self, skills_dir: Path) -> None:
        """初始化管理器。

        Args:
            skills_dir: 存放各 Skill 子目录的根路径。
        """
        self._skills_dir: Path = skills_dir
        self._skills: dict[str, SkillMeta] = {}

    def discover(self) -> None:
        """启动时调用一次：遍历子目录读取 SKILL.md 并解析 front matter。

        无 SKILL.md、解析失败或缺少 name/description 的项跳过并告警，重复调用会清空后重新发现。
        """
        self._skills.clear()
        if not self._skills_dir.exists():
            logger.warning("Skill 目录不存在: %s", self._skills_dir)
            return

        for skill_file in sorted(self._skills_dir.glob("*/SKILL.md")):
            try:
                text: str = skill_file.read_text(encoding="utf-8")
            except OSError as e:
                logger.warning("读取 SKILL.md 失败 %s: %s", skill_file, e)
                continue
            fm, _body = self._split_front_matter(text)
            name: str | None = fm.get("name")
            if not name:
                logger.warning("SKILL.md 缺少 name，跳过: %s", skill_file)
                continue
            description: str | None = fm.get("description")
            if not description:
                logger.warning("SKILL.md 缺少 description，跳过: %s", skill_file)
                continue
            self._skills[name] = SkillMeta(
                name=name,
                description=description,
                scenarios=list(fm.get("scenarios", []) or []),
                path=skill_file,
            )
            logger.info("已加载 Skill: %s", name)

    def get_catalog(self) -> str:
        """生成 Level 0 目录文本（常驻上下文），每行一个 Skill 摘要。"""
        if not self._skills:
            return ""
        lines: list[str] = []
        for meta in self._skills.values():
            scenarios: str = ",".join(meta.scenarios)
            lines.append(f"{meta.name} | {meta.description} | 适用场景: {scenarios}")
        return "\n".join(lines)

    def fetch(self, name: str) -> str:
        """返回指定 Skill 的完整定义正文（Level 1 按需披露）。

        Args:
            name: Skill 名称。

        Returns:
            SKILL.md 正文（front matter 之后内容）；不存在时返回错误提示。
        """
        meta: SkillMeta | None = self._skills.get(name)
        if meta is None:
            return f"未找到 Skill: {name}（可用: {', '.join(self._skills) or '无'}）"
        try:
            text: str = meta.path.read_text(encoding="utf-8")
        except OSError as e:
            return f"读取 Skill {name} 失败: {e}"
        _fm, body = self._split_front_matter(text)
        return body

    @staticmethod
    def _split_front_matter(text: str) -> tuple[dict[str, Any], str]:
        """将 markdown 文本分割为 front matter 字典与正文。

        Args:
            text: SKILL.md 原始文本。

        Returns:
            (front_matter, body)；无合法 front matter 时返回 ({}, 全文)。
        """
        match: re.Match[str] | None = SkillManager._FRONT_MATTER_RE.match(text)
        if match is None:
            return {}, text
        raw_fm: str = match.group(1)
        body: str = text[match.end():]
        try:
            fm: dict[str, Any] = yaml.safe_load(raw_fm) or {}
        except yaml.YAMLError as e:
            logger.warning("解析 SKILL.md front matter 失败: %s", e)
            fm = {}
        return fm, body


class SkillBlock:
    """技能目录层格式化器：把已发现 Skill 目录渲染为【可用技能目录】上下文块。"""

    @staticmethod
    def format(state: AgentState) -> str:
        """渲染【可用技能目录】块。

        目录由 SkillManager 现场提供，此处仅承接统一的 AgentState 入参签名。

        Args:
            state: 当前 Agent 状态。

        Returns:
            技能目录文本块；无技能或 SkillManager 未就绪时返回空字符串。
        """
        _ = state
        manager: SkillManager | None = get_skill_manager()
        catalog: str = manager.get_catalog() if manager is not None else ""
        return f"【可用技能目录】\n{catalog}" if catalog else ""


_instance: SkillManager | None = None


def get_skill_manager() -> SkillManager | None:
    """返回模块级 SkillManager 单例，未初始化时为 None。"""
    return _instance


def set_skill_manager(mgr: SkillManager) -> None:
    """写入模块级 SkillManager 单例。

    Args:
        mgr: 待注册的 SkillManager 实例。
    """
    global _instance
    _instance = mgr
