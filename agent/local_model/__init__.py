"""agent.local_model — 本地模型公共能力：本地模型管理器与各类本地模型。"""
from agent.local_model.embedding import EmbeddingModel
from agent.local_model.local_model import LocalModel, get_local_model, set_local_model

__all__ = ["EmbeddingModel", "LocalModel", "get_local_model", "set_local_model"]
