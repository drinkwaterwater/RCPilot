"""powershell_exec 工具：在本机 PowerShell 执行命令以采集诊断证据。

安全设计：本工具通过 ToolMeta.require_approval=True 声明「执行前需用户人工许可」，
许可门禁由 agent.harness.tools.approval_gate 统一拦截实现；工具本体只负责执行，
不再自行处理审批。未注入审批器（如无人值守）时门禁一律拒绝，命令不会运行。
"""
from __future__ import annotations

import subprocess

from langchain_core.messages import ToolMessage
from langgraph.prebuilt import ToolRuntime
from langgraph.types import Command

from agent.harness.tools import ToolMeta, register_tool

_DEFAULT_TIMEOUT: float = 60.0


def _run_powershell(command: str, *, timeout: float = _DEFAULT_TIMEOUT) -> str:
    """在本机以 PowerShell 执行命令，返回合并后的输出文本（含退出码 / stdout / stderr）。

    子进程以无窗口方式创建（不继承父控制台），并前置抑制进度流，
    避免 Test-NetConnection 等 cmdlet 的进度输出直写控制台缓冲区，
    踩坏 CLI 正在渲染的审批面板 / 流式输出。

    Args:
        command: 待执行的 PowerShell 命令字符串。
        timeout: 单条命令最长执行秒数，超时即终止，默认 60s。

    Returns:
        人类可读的执行结果文本；超时、找不到解释器或其他异常均转为说明性文本而非抛出。
    """
    argv: list[str] = [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        "$ProgressPreference='SilentlyContinue'; " + command,
    ]
    try:
        proc: subprocess.CompletedProcess[str] = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return f"[超时] 命令执行超过 {timeout:.0f}s 已被终止。"
    except FileNotFoundError:
        return "[错误] 未找到 powershell 可执行文件（该工具仅支持 Windows）。"
    except Exception as e:  # noqa: BLE001 - 执行异常统一转为文本回填，避免中断主图
        return f"[异常] {type(e).__name__}: {e}"

    out: str = (proc.stdout or "").strip()
    err: str = (proc.stderr or "").strip()
    parts: list[str] = [f"[退出码 {proc.returncode}]"]
    if out:
        parts.append(f"[stdout]\n{out}")
    if err:
        parts.append(f"[stderr]\n{err}")
    return "\n".join(parts)


def _reply(runtime: ToolRuntime, content: str) -> Command:
    """构造仅写回一条 ToolMessage 的 Command（不改动其他 state）。"""
    return Command(update={
        "messages": [ToolMessage(content=content, tool_call_id=runtime.tool_call_id)]
    })


TOOL_META: ToolMeta = ToolMeta(
    name="run_powershell",
    description=(
        "在本机 Windows PowerShell 中执行命令以采集诊断证据（如进程、端口、服务状态、"
        "系统信息、日志片段等）。每次调用都会在执行前请求用户人工许可：用户拒绝则不执行，"
        "未获授权环境下一律不执行。调用时必须在 purpose 参数中用一句中文说明本次命令"
        "要验证什么（审批面板会展示给用户）；命令应尽量只读、聚焦当前假设，"
        "避免修改系统状态的高危操作。相互独立的探测应合并进一条命令批量执行，"
        "总时长控制在 60 秒超时内；复用已有结果，不重复同参数命令。"
    ),
    namespace="action",
    permission_level=3,
    require_approval=True,
)


@register_tool(TOOL_META)
def run_powershell(command: str, purpose: str, runtime: ToolRuntime = None) -> Command:
    """在本机执行 PowerShell 命令并回填结果（执行前的人工许可由 approval_gate 统一处理）。

    Args:
        command: 待执行的 PowerShell 命令字符串。
        purpose: 一句中文说明本次命令的排查目的，供用户在审批时理解意图。

    Returns:
        Command 写回一条 ToolMessage：内容为「已执行 + 输出」或「命令为空」说明。
    """
    cmd: str = str(command or "").strip()
    if not cmd:
        return _reply(runtime, "[未执行] 命令为空。")
    output: str = _run_powershell(cmd)
    return _reply(runtime, f"[已执行] {cmd}\n{output}")
