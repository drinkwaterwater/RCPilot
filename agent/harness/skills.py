"""agent.harness.skills — Skill 注册表与渐进式披露管理。"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from base.config import get_extension_disabled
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


_FRONT_MATTER_RE: re.Pattern[str] = re.compile(
    r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*\r?\n?",
    re.DOTALL,
)


def _split_front_matter(text: str, source: str) -> tuple[dict[str, Any], str]:
    """将 markdown 文本分割为 front matter 字典与正文。

    Args:
        text: SKILL.md 原始文本。
        source: 来源文件路径，用于报错信息定位。

    Returns:
        (front_matter, body)。

    Raises:
        ValueError: 缺少 front matter 块、YAML 解析失败或 front matter 非键值映射时抛出。
    """
    match: re.Match[str] | None = _FRONT_MATTER_RE.match(text)
    if match is None:
        raise ValueError(f"SKILL.md 缺少 front matter: {source}")
    raw_fm: str = match.group(1)
    body: str = text[match.end():]
    try:
        parsed: Any = yaml.safe_load(raw_fm)
    except yaml.YAMLError as e:
        raise ValueError(f"SKILL.md front matter 解析失败: {source}: {e}") from e
    if not isinstance(parsed, dict):
        raise ValueError(f"SKILL.md front matter 须为键值映射: {source}")
    return parsed, body


def load_skill_file(skill_file: Path) -> SkillMeta:
    """读取单个 SKILL.md 并解析为 SkillMeta。

    Args:
        skill_file: SKILL.md 文件路径。

    Returns:
        解析成功的元数据。

    Raises:
        ValueError: front matter 非法或缺少 name / description 时抛出。
        OSError: 读取文件失败时抛出。
    """
    text: str = skill_file.read_text(encoding="utf-8")
    fm, _body = _split_front_matter(text, str(skill_file))
    name: str | None = fm.get("name")
    if not name:
        raise ValueError(f"SKILL.md 缺少 name: {skill_file}")
    description: str | None = fm.get("description")
    if not description:
        raise ValueError(f"SKILL.md 缺少 description: {skill_file}")
    return SkillMeta(
        name=name,
        description=description,
        scenarios=list(fm.get("scenarios", []) or []),
        path=skill_file,
    )


_SKILL_REGISTRY: dict[str, SkillMeta] = {}


def register_skill(meta: SkillMeta) -> None:
    """登记一个 Skill 定义（extensions/skills/ 自动扫描时调用）。

    命中 extensions.skills.disable 名单的 Skill 不登记；同名重复登记报错。

    Args:
        meta: Skill 元数据。

    Raises:
        ValueError: 同名 Skill 已登记时抛出。
    """
    if meta.name in get_extension_disabled("skills"):
        logger.info("Skill 已在禁用名单，跳过登记: %s", meta.name)
        return
    if meta.name in _SKILL_REGISTRY:
        raise ValueError(f"Skill 重复注册: {meta.name}")
    _SKILL_REGISTRY[meta.name] = meta
    logger.info("已注册 Skill: %s", meta.name)


def get_skills() -> list[SkillMeta]:
    """返回全部已注册的 Skill 定义。"""
    return list(_SKILL_REGISTRY.values())


class SkillManager:
    """Skill 渐进式披露管理器：从注册表承接已登记 Skill，提供目录与正文。"""

    def __init__(self, skills: list[SkillMeta]) -> None:
        """初始化管理器。

        Args:
            skills: 已注册的 Skill 元数据列表。
        """
        self._skills: dict[str, SkillMeta] = {m.name: m for m in skills}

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
            _fm, body = _split_front_matter(text, str(meta.path))
        except (OSError, ValueError) as e:
            return f"读取 Skill {name} 失败: {e}"
        return body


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
