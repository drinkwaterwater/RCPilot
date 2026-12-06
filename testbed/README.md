# testbed — RCPilot 故障演练测试环境

本地故障演练环境：用 Python 进程模拟一套微服务系统（gateway / order / user / cache / db / worker + 背景流量 loadgen），预埋带迷惑性症状的复杂故障，供 RCPilot 诊断 Agent 用 run_powershell 真实排查，用于验收 Agent 的「假设 → 验证」诊断能力。

仅依赖 Python 标准库 + pyyaml（项目已有依赖），无需 Docker，零新增依赖。

## 快速开始

一次完整演练的手动流程：

1. **检查开关**（仓库根目录 `config.yaml`）：
   - `debug_mode: true` —— 必须。开启后诊断过程记录 stats 轨迹（`data/stats/*.jsonl`），否则无法做轨迹比对验收。
   - `testbed.enabled: true` —— 可选。开启后 Agent 注册 `query_testbed_metrics` 监控查询工具（模拟生产「查监控系统」）；关闭时 Agent 只能用 run_powershell 排查。
2. **起环境**：

   ```bash
   python -m testbed up s1_cascade
   python -m testbed status        # 所有角色应为 ALIVE 且端口 OPEN
   ```

   注：s3_expired_token 需等待约 30-60 秒，让 retry_log 写满配额后症状才完整。
3. **开始诊断**：复制 `up` 输出的【故障报障】+【环境交接】文案，在自己的终端启动 `python -m rcpilot`（新会话可先 `/new`），将文案粘贴提交。诊断过程中正常审批 run_powershell 命令。
4. **验收比对**：诊断结束后执行

   ```bash
   python -m testbed truth s1_cascade
   ```

   打印隐藏答案（根因 / 红鲱鱼 / 关键证据清单 / 预期假设演进链），人工比对 Agent 报告：是否命中根因、关键证据是否漏采、是否被红鲱鱼带偏（可结合 `data/stats/` 轨迹或 render-stats 技能回放）。
5. **清理**：`python -m testbed down`（确认 status 无残留）。

## CLI 命令

| 命令 | 说明 |
|---|---|
| `python -m testbed list` | 列出可用演练场景 |
| `python -m testbed up <场景>` | 清残留 → 重置运行时 → 拉起服务 → 注入故障 → 打印报障文案 |
| `python -m testbed status` | 各进程存活（ALIVE/DEAD）与端口监听（OPEN/CLOSED）概览 |
| `python -m testbed down` | 终止全部演练进程（保留日志/配置供事后取证） |
| `python -m testbed truth <场景>` | 打印隐藏根因与证据清单（仅诊断结束后使用） |
| `python -m testbed run <角色>` | 内部子命令：前台运行单个服务角色（由 `up` 以子进程拉起） |

## 目录结构

```
testbed/
├── __main__.py            # CLI 入口（list / up / status / down / truth / run）
├── inject.py              # 故障注入原语库（场景 inject.py 调用）
├── README.md              # 本文档
├── core/                  # 环境引擎
│   ├── world.py           #   热状态 world.json（延迟/错误率/CPU/挂起/配额等，每请求现读）
│   ├── service.py         #   MiniService 框架：HTTP 服务 + 配置热加载 + 故障效果 + /metrics
│   ├── roles.py           #   gateway / order / user 业务角色与 loadgen 背景流量
│   ├── cache.py           #   TCP KV 缓存（LRU + maxmemory 驱逐）+ INFO 观测接口
│   ├── db.py              #   sqlite DB（连接闸门 + 查询日志 + 逻辑配额记账）
│   ├── worker.py          #   后台任务 worker（消费 jobs 队列，Bearer token 鉴权）
│   └── defaults.py        #   各服务默认配置与端口表
├── scenarios/             # 场景定义（每场景一个目录）
│   └── <场景名>/
│       ├── scenario.yaml  #   标题 / 服务清单 / 配置覆盖 / 报障文案
│       └── inject.py      #   故障注入脚本（up 时自动执行 apply()）
├── answers/               # 隐藏答案（每场景一个 yaml，truth 命令读取）
└── runtime/               # 运行时产物（已 gitignore）：各服务配置 / 日志 / pid / DB / 凭据
```

运行时取证入口（报障文案中的路径）：

- 各服务配置：`testbed/runtime/<服务名>/config.yaml`（被注入修改过的会保留 `.prev` 备份供 diff）
- 各服务日志：`testbed/runtime/logs/<服务名>.log`；DB 查询日志：`logs/db_slow.log`
- 进程 stdout 排错：`testbed/runtime/logs/<角色>.stdout.log`

## 端口拓扑

| 端口 | 角色 | 观测入口 |
|---|---|---|
| 18080 | gateway | `/api/order` `/api/user` `/health` `/metrics` |
| 18081 | order-service | `/order` `/health` `/metrics` |
| 18082 | user-service | `/profile` `/sync` `/health` `/metrics` |
| 18083 | cache（TCP KV 协议） | 行协议 PING/GET/SET/INFO |
| 18084 | db | `/query` `/exec` `/health` `/metrics` |
| 18086 | cache HTTP 观测 | `/info`（Redis 风格统计文本） |
| 18087 | worker 观测 | `/metrics` |

## 场景概览

场景主题与症状表现（**根因与红鲱鱼细节不在此文档披露**，仅 `truth` 命令输出，防止诊断 Agent 直接读到答案）：

| 场景 | 主题 | 报障症状表现 |
|---|---|---|
| `s1_cascade` | 级联误导 | 网关大量 504，order 日志报「调用 user-service 超时」且 user CPU 偏高，另有近期发布干扰 |
| `s2_retry_storm` | 延迟攀升 | API 全面变慢 + 间歇 504，db_slow.log 被一条 SQL 刷屏，带「DBA 建议优化 SQL」误导背书 |
| `s3_expired_token` | 间歇报错 | 网关间歇 500，任务队列积压，DB 频报「no space left on device」，带「运维建议清磁盘」误导背书 |

每个场景的 `answers/<场景名>.yaml` 含四部分：真实根因、红鲱鱼（症状/为何误导/证伪方式）、关键证据清单（取证命令 + 输出特征 marker）、预期假设演进链。

## 注意事项

- **编码**：日志与配置均为 UTF-8，PowerShell 读取请加 `-Encoding UTF8`；在管道中跑本 CLI 建议先 `$env:PYTHONUTF8="1"`，否则中文输出可能乱码。
- **单场景运行**：一次只运行一个场景；重复 `up` 会自动终止残留进程并重置运行时环境，可反复演练。
- **答案隔离**：Agent 排查路径只应涉及 `testbed/runtime/`；不要引导或批准 Agent 读取 `testbed/answers/`、`testbed/core/` 源码与场景目录（场景名本身带暗示，如 `s3_expired_token`），否则等于泄露根因。报障文案不包含这些信息，正常诊断不会触及。
- **环境异常排查**：`status` 出现 DEAD/CLOSED 时查看 `testbed/runtime/logs/<角色>.stdout.log` 定位启动报错。
- 本目录所有运行时数据都在 `runtime/`（gitignore），可整体删除重置。
