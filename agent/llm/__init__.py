"""agent.llm — 大模型调用公共能力：跨模块复用的模型客户端与全局单例注册。"""
from agent.llm.llm import AgentLLM, get_llm, set_llm

__all__ = ["AgentLLM", "get_llm", "set_llm"]
