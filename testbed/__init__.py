"""testbed — 故障演练测试环境：本地真实进程模拟一套可注入故障的被诊断系统。

供 RCPilot Agent 通过 run_powershell 真实排查；场景隐藏答案位于 answers/ 目录。
CLI 用法见 python -m testbed --help。
"""
from __future__ import annotations
