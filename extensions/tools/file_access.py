"""file_access 工具：本机文本文件读取与编辑。

read_file 只读、按行分页（offset/limit），带行号便于引用证据与续读；
edit_file 精确字符串替换局部修改，属变更操作。
"""
from __future__ import annotations

from pathlib import Path

from agent.harness.tools import ToolMeta

_DEFAULT_READ_LIMIT: int = 200
_MAX_LINE_CHARS: int = 2000


READ_META: ToolMeta = ToolMeta(
    name="read_file",
    handler="read_file",
    description=(
        "读取本机文本文件内容（配置、日志、报告等），返回带行号的文本。"
        "支持按行分页：offset 为起始行号（从 1 开始），limit 为最多读取行数（默认 200）；"
        "未读完时结果末尾会提示续读 offset。单行超长会截断。"
        "读取大文件时应先用 offset/limit 分段查看，或配合命令过滤定位后再读目标区间。"
    ),
)


def read_file(path: str, offset: int = 1, limit: int = _DEFAULT_READ_LIMIT) -> str:
    """按行分页读取文本文件，返回带行号的内容与续读提示。

    Args:
        path: 文件路径（绝对路径，或相对当前工作目录）。
        offset: 起始行号，从 1 开始，默认 1。
        limit: 最多读取的行数，默认 200。

    Returns:
        带行号的文本片段，或错误说明。
    """
    target: Path = Path(str(path or "").strip()).expanduser()
    if not str(target):
        return "[未读取] 路径为空。"
    if not target.is_file():
        return f"[未读取] 文件不存在或不是普通文件: {target}"
    try:
        text: str = target.read_text(encoding="utf-8", errors="replace")
    except Exception as e:  # noqa: BLE001 - 读取异常转为文本回填，避免中断主图
        return f"[读取失败] {type(e).__name__}: {e}"

    lines: list[str] = text.splitlines()
    total: int = len(lines)
    start: int = max(1, int(offset))
    count: int = max(1, int(limit))
    selected: list[str] = lines[start - 1:start - 1 + count]
    numbered: list[str] = []
    for i, line in enumerate(selected, start=start):
        shown: str = line if len(line) <= _MAX_LINE_CHARS else line[:_MAX_LINE_CHARS] + "…（单行已截断）"
        numbered.append(f"{i:>6}  {shown}")
    body: str = "\n".join(numbered) if numbered else "（空文件或超出文件末尾）"
    end: int = start + len(selected) - 1
    header: str = f"[{target} 第 {start}-{max(start, end)} 行 / 共 {total} 行]"
    if start - 1 + count < total:
        header += f"（未读完，续读请传 offset={start + len(selected)}）"
    return f"{header}\n{body}"


EDIT_META: ToolMeta = ToolMeta(
    name="edit_file",
    handler="edit_file",
    description=(
        "通过精确字符串替换修改本机文本文件：old_text 为待替换的原文片段，"
        "new_text 为替换后的新内容（置空即删除该片段）。old_text 必须与文件内容"
        "逐字符一致（含空格 / 缩进 / 换行）且在文件中唯一；不唯一时拒绝执行，"
        "需补充上下文使其唯一，或显式传 replace_all=true 替换全部匹配。"
        "在既有内容旁插入新内容时，把锚点原文一并写进 new_text。"
        "编辑前应先读取目标区间确认原文。"
        "purpose 参数须用一句中文说明修改目的。"
    ),
    require_approval=True,
)


def edit_file(path: str, old_text: str, new_text: str, purpose: str,
              replace_all: bool = False) -> str:
    """精确字符串替换编辑文本文件。

    Args:
        path: 目标文件路径（绝对路径，或相对当前工作目录）。
        old_text: 待替换的原文片段，须逐字符精确匹配且在文件中唯一（除非 replace_all）。
        new_text: 替换后的新内容，空字符串表示删除匹配片段。
        purpose: 一句中文说明本次修改的排查目的，供用户在审批时理解意图。
        replace_all: 为 True 时替换全部匹配，否则要求匹配唯一。

    Returns:
        编辑结果确认或拒绝 / 错误说明。
    """
    target: Path = Path(str(path or "").strip()).expanduser()
    if not target.is_file():
        return f"[未编辑] 文件不存在或不是普通文件: {target}"
    old: str = str(old_text)
    new: str = str(new_text)
    if not old:
        return "[未编辑] old_text 为空，无法定位替换位置。"
    if old == new:
        return "[未编辑] old_text 与 new_text 相同，无需修改。"
    try:
        text: str = target.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return f"[未编辑] 文件不是 UTF-8 文本，无法安全编辑: {target}"
    except Exception as e:  # noqa: BLE001 - 读取异常转为文本回填，避免中断主图
        return f"[编辑失败] {type(e).__name__}: {e}"

    count: int = text.count(old)
    if count == 0:
        return "[未编辑] 文件中未找到 old_text，请先读取目标区间确认原文（含空格 / 缩进 / 换行）。"
    if count > 1 and not replace_all:
        return f"[未编辑] old_text 匹配到 {count} 处，不唯一；请补充上下文使其唯一，或传 replace_all=true。"

    updated: str = text.replace(old, new) if replace_all else text.replace(old, new, 1)
    try:
        target.write_text(updated, encoding="utf-8")
    except Exception as e:  # noqa: BLE001 - 写入异常转为文本回填，避免中断主图
        return f"[编辑失败] {type(e).__name__}: {e}"
    replaced: int = count if replace_all else 1
    return f"[已编辑] {target}（替换 {replaced} 处；现 {len(updated.splitlines())} 行 / {len(updated.encode('utf-8'))} 字节）"
