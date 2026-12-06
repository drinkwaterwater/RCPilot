"""powershell_exec 工具：在本机 PowerShell 执行命令以采集诊断证据。"""
from __future__ import annotations

import subprocess

from agent.harness.tools import ToolMeta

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


TOOL_META: ToolMeta = ToolMeta(
    name="run_powershell",
    handler="run_powershell",
    description=(
        "在本机 Windows PowerShell 中执行命令以采集诊断证据（如进程、端口、服务状态、"
        "系统信息、日志片段等）。调用时必须在 purpose 参数中用一句中文说明本次命令"
        "要验证什么；命令应尽量只读、聚焦当前假设，"
        "避免修改系统状态的高危操作。相互独立的探测应合并进一条命令批量执行，"
        "总时长控制在 60 秒超时内；复用已有结果，不重复同参数命令。"
    ),
    require_approval=True,
)


def run_powershell(command: str, purpose: str) -> str:
    """在本机执行 PowerShell 命令并回填结果。

    Args:
        command: 待执行的 PowerShell 命令字符串。
        purpose: 一句中文说明本次命令的排查目的，供用户在审批时理解意图。

    Returns:
        「已执行 + 输出」或「命令为空」说明（ToolNode 自动包装为 ToolMessage）。
    """
    cmd: str = str(command or "").strip()
    if not cmd:
        return "[未执行] 命令为空。"
    output: str = _run_powershell(cmd)
    return f"[已执行] {cmd}\n{output}"
