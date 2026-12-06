"""agent.llm.llm — 大模型客户端：AgentLLM 具体实现与全局单例注册。"""
from __future__ import annotations

import os
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.tools import BaseTool
from langchain_openai import ChatOpenAI

from base.log import get_logger

logger = get_logger(__name__)

_LLM_INSTANCE: AgentLLM | None = None


def set_llm(llm: AgentLLM) -> None:
    """注册全局 AgentLLM 单例。

    Args:
        llm: AgentLLM 实例。
    """
    global _LLM_INSTANCE
    _LLM_INSTANCE = llm


def get_llm() -> AgentLLM:
    """获取全局 AgentLLM 单例。

    Returns:
        已注册的模型客户端实例。

    Raises:
        RuntimeError: 尚未调用 set_llm 注册时抛出。
    """
    if _LLM_INSTANCE is None:
        raise RuntimeError("AgentLLM 单例未注册")
    return _LLM_INSTANCE


class AgentLLM:
    """Agent 大模型客户端，支持工具绑定与按模型切换。

    初始化时根据配置列表显式创建所有模型客户端，任一项创建失败 raise Error。
    默认显式设置 HTTP 超时与重试上限，避免服务端无响应时长时间静默卡死。
    """

    _TEMPERATURE: float = 0.2
    _TIMEOUT: float = 60.0
    _MAX_RETRIES: int = 1 

    def __init__(self, config: list[dict[str, Any]]) -> None:
        """初始化并创建所有模型客户端。

        Args:
            config: 字典列表，每项必须包含 model、base_url、api_key_env；可选 timeout与 max_retries。

        Raises:
            KeyError: 配置项缺少必需字段时抛出。
            ValueError: 环境变量未设置或客户端创建失败时抛出。
        """
        if not config:
            raise ValueError("llm 配置列表不能为空")

        self._clients: dict[str, ChatOpenAI] = {}
        self._default_model: str = ""

        for entry in config:
            model: str = entry["model"]
            base_url: str = entry["base_url"]
            api_key_env: str = entry["api_key_env"]

            api_key: str | None = os.getenv(api_key_env)
            if not api_key:
                raise ValueError(
                    f"模型 {model} 所需环境变量 {api_key_env} 未设置"
                )

            timeout: float = float(entry.get("timeout", self._TIMEOUT))
            max_retries: int = int(entry.get("max_retries", self._MAX_RETRIES))

            try:
                client = ChatOpenAI(
                    model=model,
                    base_url=base_url,
                    api_key=api_key,
                    temperature=self._TEMPERATURE,
                    streaming=True,
                    stream_usage=True,
                    timeout=timeout,
                    max_retries=max_retries,
                )
            except Exception as e:
                raise ValueError(f"模型 {model} 客户端创建失败: {e}") from e

            self._clients[model] = client
            if not self._default_model:
                self._default_model = model
            logger.info("已创建模型客户端: %s (%s)", model, base_url)

    def invoke(
        self,
        messages: list[BaseMessage],
        tools: list[BaseTool] | None = None,
        *,
        model: str = "",
    ) -> AIMessage:
        """调用大模型并返回回复消息。

        Args:
            messages: 作为本次调用完整上下文的消息列表。
            tools: LangChain BaseTool 列表；为 None 或空时不绑定工具。
            model: 指定模型；为空时使用配置列表中的第一个模型。

        Returns:
            模型输出的 AIMessage。

        Raises:
            KeyError: 指定的 model 不存在时抛出。
        """
        target: str = model or self._default_model
        if target not in self._clients:
            raise KeyError(f"模型 {target} 未注册，可用: {list(self._clients.keys())}")

        runnable: Any = self._clients[target]
        if tools:
            runnable = runnable.bind_tools(tools)
        reply: AIMessage = runnable.invoke(messages)
        return reply

    async def ainvoke(
        self,
        messages: list[BaseMessage],
        tools: list[BaseTool] | None = None,
        *,
        model: str = "",
    ) -> AIMessage:
        """异步调用大模型并返回回复消息。

        Args:
            messages: 作为本次调用完整上下文的消息列表。
            tools: LangChain BaseTool 列表；为 None 或空时不绑定工具。
            model: 指定模型；为空时使用当前默认模型。

        Returns:
            模型输出的 AIMessage。

        Raises:
            KeyError: 指定的 model 不存在时抛出。
        """
        target: str = model or self._default_model
        if target not in self._clients:
            raise KeyError(f"模型 {target} 未注册，可用: {list(self._clients.keys())}")

        runnable: Any = self._clients[target]
        if tools:
            runnable = runnable.bind_tools(tools)
        return await runnable.ainvoke(messages)

    @property
    def models(self) -> list[str]:
        """已注册的全部模型名列表。"""
        return list(self._clients.keys())

    @property
    def current_model(self) -> str:
        """当前默认模型名。"""
        return self._default_model

    def set_default(self, model: str) -> None:
        """切换默认模型。

        Args:
            model: 目标模型名，须为已注册模型之一。

        Raises:
            KeyError: 指定的 model 不存在时抛出。
        """
        if model not in self._clients:
            raise KeyError(f"模型 {model} 未注册，可用: {list(self._clients.keys())}")
        self._default_model = model
        logger.info("默认模型已切换为: %s", model)
