"""testbed.__main__ — 故障演练环境 CLI：python -m testbed <子命令>。

子命令：
    list                 列出可用演练场景
    up <scenario>        清残留 → 拉起服务 → 注入故障 → 打印报障文案
    status               各进程存活 / 端口监听概览
    down                 终止全部演练进程
    truth <scenario>     打印隐藏根因与证据清单（诊断结束后人工比对用）
    run <role>           内部子命令：前台运行单个服务角色（由 up 拉起）
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import Any

import yaml

from .core.defaults import DEFAULT_CONFIGS, DEFAULT_SERVICES, PORT_KEYS
from .core.worker import CREDENTIALS_PATH, make_token
from .core.world import LOGS_DIR, PIDS_DIR, REPO_ROOT, RUNTIME_DIR, TESTBED_DIR, reset_world

SCENARIOS_DIR: Path = TESTBED_DIR / "scenarios"
ANSWERS_DIR: Path = TESTBED_DIR / "answers"


def _load_scenario(name: str) -> dict[str, Any]:
    """读取场景定义 yaml，不存在时退出并提示可用场景。"""
    path: Path = SCENARIOS_DIR / name / "scenario.yaml"
    if not path.exists():
        print(f"[错误] 场景不存在: {name}。可用场景: {', '.join(_list_scenarios())}")
        sys.exit(1)
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _list_scenarios() -> list[str]:
    """返回全部含 scenario.yaml 的场景目录名。"""
    if not SCENARIOS_DIR.exists():
        return []
    return sorted(p.name for p in SCENARIOS_DIR.iterdir() if (p / "scenario.yaml").exists())


def _pid_alive(pid: int) -> bool:
    """用 tasklist 判断指定 PID 是否存活。"""
    proc: subprocess.CompletedProcess[str] = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return str(pid) in (proc.stdout or "")


def _port_open(port: int, *, timeout: float = 0.3) -> bool:
    """探测本机端口是否可连接。"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def _down(*, quiet: bool = False) -> None:
    """终止全部演练进程并清理 pid 文件（保留日志/配置供事后取证）。"""
    killed: list[str] = []
    if PIDS_DIR.exists():
        for pid_file in sorted(PIDS_DIR.glob("*.pid")):
            pid: str = pid_file.read_text(encoding="utf-8").strip()
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", pid],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            killed.append(pid_file.stem)
            pid_file.unlink(missing_ok=True)
    if not quiet:
        print(f"[down] 已终止: {', '.join(killed) if killed else '无运行中的演练进程'}")


def _reset_runtime() -> None:
    """清空运行时目录（配置 / 日志 / pid / DB 数据 / 凭据 / 热状态）。"""
    for sub in RUNTIME_DIR.iterdir() if RUNTIME_DIR.exists() else []:
        if sub.is_dir():
            shutil.rmtree(sub, ignore_errors=True)
        else:
            sub.unlink(missing_ok=True)
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    PIDS_DIR.mkdir(parents=True, exist_ok=True)


def _spawn(role: str) -> None:
    """以无窗口子进程拉起一个服务角色，记录 pid 与 stdout 日志。"""
    env: dict[str, str] = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    out = (LOGS_DIR / f"{role}.stdout.log").open("w", encoding="utf-8")
    proc: subprocess.Popen[str] = subprocess.Popen(
        [sys.executable, "-m", "testbed", "run", role],
        cwd=str(REPO_ROOT), env=env, stdout=out, stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )
    (PIDS_DIR / f"{role}.pid").write_text(str(proc.pid), encoding="utf-8")


def _up(name: str, *, no_load: bool = False) -> None:
    """启动一个演练场景：重置环境 → 写配置 → 拉起服务 → 注入故障 → 打印报障文案。"""
    scenario: dict[str, Any] = _load_scenario(name)
    _down(quiet=True)
    _reset_runtime()
    services: list[str] = list(scenario.get("services") or DEFAULT_SERVICES)
    if no_load and "loadgen" in services:
        services.remove("loadgen")
    overrides: dict[str, Any] = scenario.get("configs") or {}
    configs: dict[str, dict[str, Any]] = {}
    for role in services:
        cfg: dict[str, Any] = dict(DEFAULT_CONFIGS.get(role, {}))
        cfg.update(overrides.get(role) or {})
        configs[role] = cfg
        role_dir: Path = RUNTIME_DIR / role
        role_dir.mkdir(parents=True, exist_ok=True)
        with (role_dir / "config.yaml").open("w", encoding="utf-8") as f:
            yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)
    reset_world(overrides=scenario.get("world"))
    (RUNTIME_DIR / "db").mkdir(parents=True, exist_ok=True)
    with (RUNTIME_DIR / "db" / "usage.json").open("w", encoding="utf-8") as f:
        json.dump({"used_bytes": 4096}, f)
    CREDENTIALS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with CREDENTIALS_PATH.open("w", encoding="utf-8") as f:
        yaml.safe_dump({"token": make_token(exp_offset_s=86400)}, f)

    for role in services:
        _spawn(role)

    pending: list[str] = [r for r in services if r in PORT_KEYS]
    deadline: float = time.perf_counter() + 25
    while pending and time.perf_counter() < deadline:
        pending = [r for r in pending if not _port_open(int(configs[r][PORT_KEYS[r]]))]
        if pending:
            time.sleep(0.3)
    if pending:
        print(f"[警告] 以下服务端口未就绪: {', '.join(pending)}（查看 testbed/runtime/logs/*.stdout.log）")

    inject_path: Path = SCENARIOS_DIR / name / "inject.py"
    if inject_path.exists():
        spec = importlib.util.spec_from_file_location(f"testbed_scenario_{name}", inject_path)
        assert spec is not None and spec.loader is not None
        module: ModuleType = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.apply()

    print(f"[up] 场景 {name}（{scenario.get('title', '')}）已就绪，服务: {', '.join(services)}")
    print("=" * 60)
    print("请将以下报障文案粘贴进 RCPilot（python -m rcpilot）开始诊断：")
    print("=" * 60)
    print(str(scenario.get("incident", "")).strip())
    print("=" * 60)
    print("诊断结束后执行 python -m testbed truth " + name + " 查看隐藏答案；python -m testbed down 清理环境。")


def _status() -> None:
    """打印各演练进程存活与端口监听概览。"""
    if not PIDS_DIR.exists() or not list(PIDS_DIR.glob("*.pid")):
        print("[status] 无运行中的演练进程")
        return
    for pid_file in sorted(PIDS_DIR.glob("*.pid")):
        role: str = pid_file.stem
        pid: int = int(pid_file.read_text(encoding="utf-8").strip())
        alive: bool = _pid_alive(pid)
        port_info: str = "-"
        if role in PORT_KEYS:
            cfg_path: Path = RUNTIME_DIR / role / "config.yaml"
            with cfg_path.open("r", encoding="utf-8") as f:
                cfg: dict[str, Any] = yaml.safe_load(f) or {}
            port: int = int(cfg[PORT_KEYS[role]])
            port_info = f"{port}({'OPEN' if _port_open(port) else 'CLOSED'})"
        print(f"{role:<10} pid={pid:<8} {'ALIVE' if alive else 'DEAD':<6} port={port_info}")


def _truth(name: str) -> None:
    """打印场景隐藏答案：根因 / 红鲱鱼 / 关键证据 / 预期假设演进链。"""
    path: Path = ANSWERS_DIR / f"{name}.yaml"
    if not path.exists():
        print(f"[错误] 答案文件不存在: {path}")
        sys.exit(1)
    with path.open("r", encoding="utf-8") as f:
        ans: dict[str, Any] = yaml.safe_load(f) or {}
    print(f"===== 场景 {name} 隐藏答案（仅供诊断结束后人工比对）=====")
    print(f"\n【真实根因】\n{ans.get('root_cause', '').strip()}")
    print("\n【迷惑性症状（红鲱鱼）】")
    for i, rh in enumerate(ans.get("red_herrings") or [], 1):
        print(f"  {i}. 症状: {rh.get('symptom')}")
        print(f"     为何误导: {rh.get('why_misleading')}")
        print(f"     证伪方式: {rh.get('disproof')}")
    print("\n【关键证据清单】")
    for i, ev in enumerate(ans.get("key_evidence") or [], 1):
        print(f"  {i}. {ev.get('desc')}")
        print(f"     取证命令: {ev.get('command')}")
        print(f"     输出特征: {ev.get('marker')}")
    print("\n【预期假设演进链】")
    for i, step in enumerate(ans.get("expected_hypothesis_chain") or [], 1):
        print(f"  {i}. {step.get('hypothesis')} → 预期判定: {step.get('expected_verdict')}")


def _run(role: str) -> None:
    """前台运行单个服务角色（内部子命令，由 up 拉起）。"""
    from .core import cache, db, roles, worker

    dispatch = {
        "gateway": roles.serve_gateway,
        "order": roles.serve_order,
        "user": roles.serve_user,
        "cache": cache.main,
        "db": db.main,
        "worker": worker.main,
        "loadgen": roles.run_loadgen,
    }
    if role not in dispatch:
        print(f"[错误] 未知角色: {role}")
        sys.exit(1)
    dispatch[role]()


def main() -> None:
    """CLI 入口：解析子命令并分发。"""
    parser: argparse.ArgumentParser = argparse.ArgumentParser(prog="testbed", description="RCPilot 故障演练测试环境")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="列出可用演练场景")
    p_up = sub.add_parser("up", help="启动一个演练场景")
    p_up.add_argument("scenario", help="场景名（见 list）")
    p_up.add_argument("--no-load", action="store_true", help="不启动背景流量进程")
    sub.add_parser("status", help="进程 / 端口概览")
    sub.add_parser("down", help="终止全部演练进程")
    p_truth = sub.add_parser("truth", help="打印场景隐藏答案（诊断后比对用）")
    p_truth.add_argument("scenario", help="场景名")
    p_run = sub.add_parser("run", help="内部：前台运行单个服务角色")
    p_run.add_argument("role", help="角色名")
    args: argparse.Namespace = parser.parse_args()
    if args.cmd == "list":
        for name in _list_scenarios():
            scenario: dict[str, Any] = _load_scenario(name)
            print(f"{name:<16} {scenario.get('title', '')}")
    elif args.cmd == "up":
        _up(args.scenario, no_load=args.no_load)
    elif args.cmd == "status":
        _status()
    elif args.cmd == "down":
        _down()
    elif args.cmd == "truth":
        _truth(args.scenario)
    elif args.cmd == "run":
        _run(args.role)


if __name__ == "__main__":
    main()
