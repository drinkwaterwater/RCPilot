"""RCPilot Stats Viewer — 本地 Web 服务，LangSmith 风格浏览诊断统计数据。

用法:
    python .qoder/skills/render-stats/scripts/serve.py [--port 8765] [--no-browser]

启动后浏览器访问 http://localhost:8765 即可查看。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import webbrowser
from datetime import datetime
from http.server import HTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from threading import Timer
from urllib.parse import urlparse, unquote

# ---------- 路径 ----------
PROJECT_ROOT: Path = Path(__file__).resolve().parents[4]
STATS_DIR: Path = PROJECT_ROOT / "data" / "stats"

# ---------- 文件发现 ----------
# 新格式: {thread_id}_{title}.jsonl  (thread_id 为 32 位 hex)
# 旧格式: {YYYYMMDD}_{HHMMSS}_{title}.jsonl
_RE_NEW: re.Pattern[str] = re.compile(
    r"^(?P<thread_id>[0-9a-f]{32})_(?P<title>.+)\.jsonl$"
)
_RE_OLD: re.Pattern[str] = re.compile(
    r"^(?P<date>\d{8})_(?P<time>\d{6})_(?P<title>.+)\.jsonl$"
)


def _parse_file_info(p: Path) -> tuple[str, str, str]:
    """解析文件名为 (thread_id, title, time_str)。"""
    m = _RE_NEW.match(p.name)
    if m:
        # 新格式：从文件第一行提取时间
        time_str: str = _extract_first_ts(p)
        return m["thread_id"], m["title"], time_str
    m = _RE_OLD.match(p.name)
    if m:
        dt = datetime.strptime(f"{m['date']}_{m['time']}", "%Y%m%d_%H%M%S")
        return "", m["title"], dt.strftime("%Y-%m-%d %H:%M:%S")
    # 兆容任意命名
    return "", p.stem, ""


def _extract_first_ts(path: Path) -> str:
    """从 JSONL 第一行提取 ts 字段作为会话开始时间。"""
    try:
        with path.open("r", encoding="utf-8") as f:
            first: str = f.readline().strip()
        if first:
            obj: dict = json.loads(first)
            ts: str = obj.get("ts", "")
            if ts:
                return ts.replace("T", " ")[:19]
    except Exception:
        pass
    return ""


def discover_files() -> list[tuple[str, str, str, Path]]:
    """返回所有 .jsonl 文件信息: (thread_id, title, time_str, path)，按时间倒序。"""
    results: list[tuple[str, str, str, Path]] = []
    if not STATS_DIR.exists():
        return results
    for p in STATS_DIR.glob("*.jsonl"):
        tid, title, time_str = _parse_file_info(p)
        results.append((tid, title, time_str, p))
    # 按文件修改时间倒序
    results.sort(key=lambda x: x[3].stat().st_mtime, reverse=True)
    return results





# ---------- 数据加载 ----------
def load_session(path: Path) -> list[dict]:
    """加载单个 JSONL 文件为事件列表。"""
    events: list[dict] = []
    for raw in path.read_text("utf-8").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            events.append(json.loads(raw))
        except json.JSONDecodeError:
            events.append({"_parse_error": True, "_raw": raw[:500]})
    return events


def compute_session_stats(events: list[dict]) -> dict:
    """从事件列表计算会话级别统计。"""
    stats: dict = {
        "rounds": 0,
        "llm_calls": 0,
        "tool_execs": 0,
        "errors": 0,
        "phases": [],
        "total_input_tokens": 0,
        "total_output_tokens": 0,
    }
    seen_rounds: set[int] = set()
    for ev in events:
        event_type: str = ev.get("event", "")
        match event_type:
            case "round_start":
                r: int = ev.get("round", 0)
                if r not in seen_rounds:
                    seen_rounds.add(r)
                    stats["rounds"] += 1
            case "llm_call":
                stats["llm_calls"] += 1
                usage: dict = (ev.get("response") or {}).get("usage_metadata") or {}
                stats["total_input_tokens"] += usage.get("input_tokens", 0) or 0
                stats["total_output_tokens"] += usage.get("output_tokens", 0) or 0
            case "tool_exec":
                stats["tool_execs"] += 1
            case "error":
                stats["errors"] += 1
            case "node_update":
                delta = ev.get("delta")
                if isinstance(delta, dict) and delta.get("phase"):
                    stats["phases"].append(delta["phase"])
    return stats


# ---------- HTTP Handler ----------
class StatsHandler(BaseHTTPRequestHandler):
    """处理 API 和静态页面请求。"""

    def log_message(self, format: str, *args: object) -> None:
        pass  # 静默

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path: str = parsed.path

        if path == "/" or path == "/index.html":
            self._send_html(_load_html())
        elif path == "/api/sessions":
            self._send_json(get_session_list())
        elif path.startswith("/api/session/"):
            filename: str = unquote(path.split("/api/session/", 1)[1])
            self._send_json(get_session_detail(filename))
        else:
            self.send_error(404)

    def _send_html(self, html: str) -> None:
        body: bytes = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, data: object) -> None:
        body: bytes = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def load_session(path: Path) -> list[dict]:
    """加载单个 JSONL 文件为事件列表。"""
    events: list[dict] = []
    for raw in path.read_text("utf-8").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            events.append(json.loads(raw))
        except json.JSONDecodeError:
            events.append({"_parse_error": True, "_raw": raw[:500]})
    return events


def get_session_list() -> list[dict]:
    """构建会话列表 JSON，扫描全部 jsonl 文件，含会话级统计。"""
    result: list[dict] = []
    for tid, title, time_str, path in discover_files():
        size_kb: float = path.stat().st_size / 1024
        events: list[dict] = load_session(path)
        stats: dict = compute_session_stats(events)
        result.append({
            "filename": path.name,
            "thread_id": tid,
            "title": title,
            "time": time_str,
            "size_kb": round(size_kb, 1),
            **stats,
        })
    return result


def get_session_detail(filename: str) -> dict:
    """按需加载单个会话的完整事件。"""
    target: Path = STATS_DIR / filename
    if not target.exists() or not target.suffix == ".jsonl":
        return {"error": "not found"}
    tid, title, time_str = _parse_file_info(target)
    events: list[dict] = load_session(target)
    stats: dict = compute_session_stats(events)
    return {
        "filename": filename,
        "thread_id": tid,
        "title": title,
        "time": time_str,
        "event_count": len(events),
        "stats": stats,
        "events": events,
    }


# ---------- 前端 HTML ----------
_HTML_PATH: Path = Path(__file__).resolve().parent / "index.html"


def _load_html() -> str:
    """读取同目录下的 index.html 作为前端页面。"""
    return _HTML_PATH.read_text("utf-8")



# ---------- 入口 ----------
def main() -> None:
    parser = argparse.ArgumentParser(description="RCPilot Stats Viewer (Web)")
    parser.add_argument("--port", type=int, default=8765, help="服务端口（默认 8765）")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args()

    files: list[tuple[datetime, str, Path]] = discover_files()
    if not files:
        print(f"[错误] 目录 {STATS_DIR} 下无可识别的 JSONL 文件", file=sys.stderr)
        sys.exit(1)

    url: str = f"http://localhost:{args.port}"
    server = HTTPServer(("127.0.0.1", args.port), StatsHandler)
    print(f"[启动] RCPilot Stats Viewer → {url}")
    print(f"       发现 {len(files)} 个会话文件")
    print(f"       Ctrl+C 停止服务")

    if not args.no_browser:
        Timer(0.5, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[退出] 服务已停止")
        server.server_close()


if __name__ == "__main__":
    main()
