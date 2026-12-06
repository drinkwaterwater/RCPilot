"""agent.local_model.downloader — 魔塔社区模型下载公共能力：供各类本地模型复用。"""
from __future__ import annotations

from pathlib import Path

from base.log import get_logger

logger = get_logger(__name__)


def resolve_local_path(model_dir: Path, model_id: str) -> Path:
    """将模型 id 映射为本地目录路径（id 中的 '/' 替换为 '--'）。

    Args:
        model_dir: 本地模型根目录。
        model_id: 魔塔社区模型 id（如 BAAI/bge-large-zh-v1.5）。

    Returns:
        模型对应的本地目录路径。
    """
    return model_dir / model_id.replace("/", "--")


def download_from_modelscope(model_id: str, target: Path) -> Path:
    """从魔塔社区下载模型到本地目录。

    Args:
        model_id: 魔塔社区模型 id。
        target: 期望的本地存放目录。

    Returns:
        下载完成后的本地模型目录路径。

    Raises:
        RuntimeError: modelscope 未安装或下载失败时抛出。
    """
    try:
        from modelscope import snapshot_download
    except ImportError as e:
        raise RuntimeError("未安装 modelscope，无法从魔塔社区下载模型") from e

    target.parent.mkdir(parents=True, exist_ok=True)
    logger.info("本地未找到模型 %s，从魔塔社区下载至 %s", model_id, target)
    try:
        local_dir: str = snapshot_download(model_id, local_dir=str(target))
    except Exception as e:  # noqa: BLE001 - 下载失败统一转为 RuntimeError
        raise RuntimeError(f"从魔塔社区下载模型 {model_id} 失败: {e}") from e
    return Path(local_dir)


def ensure_model_local(model_dir: Path, model_id: str) -> Path:
    """确保模型存在于本地：本地目录存在则直接返回，否则先从魔塔社区下载。

    Args:
        model_dir: 本地模型根目录。
        model_id: 魔塔社区模型 id。

    Returns:
        本地模型目录路径。

    Raises:
        RuntimeError: 需要下载但下载失败时抛出。
    """
    target: Path = resolve_local_path(model_dir, model_id)
    path: Path = target
    if not (path / "config.json").is_file():
        path = target / "snapshots" / "master"
    if (path / "config.json").is_file():
        logger.info("检测到本地模型，跳过下载: %s", path)
        return path
    return download_from_modelscope(model_id, target)
