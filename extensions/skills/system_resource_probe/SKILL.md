---
name: system_resource_probe
description: 采集目标设备的全量系统资源信息（CPU / 内存 / 磁盘 / 网络）；本机直接用 PowerShell 采集，远程设备通过 SSH 免密登录采集。
scenarios:
  - 资源瓶颈排查
  - 性能劣化 / 响应变慢
  - 容量与健康巡检
---

# 系统资源全量采集

一次性采集目标设备的 CPU、内存、磁盘、网络四类资源快照，为「资源瓶颈」类假设提供证据。全部命令均为只读探测，不修改系统状态。

## 第一步：确定目标设备与采集通道

- **本机（运行 Agent 的 Windows 主机）**：直接用本机命令执行工具运行下文 PowerShell 命令。
- **远程设备**：通过本机命令执行工具调用系统自带的 `ssh` 客户端转发命令。开始前必须确认：
  1. 目标地址（IP / 主机名）与 SSH 端口（默认 22）；
  2. 登录用户名；
  3. 已配置 SSH 密钥免密登录。命令在无终端的同步子进程中执行，ssh 的密码提示读不到终端会挂起直至超时；向用户追问发生在两轮对话之间，无法在命令执行中途代输密码，因此**密码认证不可用**，也不要尝试先追问密码再拼进命令行（会明文泄露到审批面板与日志）；
  4. 远程操作系统类型（Linux / Windows），决定远端命令集。

  以上任一信息缺失时，先通过向用户追问的工具一次性问清，再开始采集；不要盲目尝试连接。

- SSH 连通性预检（先单独执行，失败则停止并向用户说明）：

  ```powershell
  ssh -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new <user>@<host> "echo ok"
  ```

  `BatchMode=yes` 保证认证失败立即报错而非等待输密码。预检失败常见原因：密钥未配置、主机不可达、端口错误——如实反馈用户并追问正确信息。

## 第二步：按设备类型执行采集

**执行纪律**：同一设备的四类探测合并进一条命令批量执行（用分隔标记区分段落），控制在 60 秒超时内；相互独立的多台设备可分多条命令；已有结果不重复采集。

### A. 本机 Windows

```powershell
echo '=== CPU ==='; Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,NumberOfLogicalProcessors,LoadPercentage | Format-List; Get-Counter '\Processor(_Total)\% Processor Time' -SampleInterval 1 -MaxSamples 3 | ForEach-Object { $_.CounterSamples | Select-Object Path,CookedValue }; echo '=== MEMORY ==='; Get-CimInstance Win32_OperatingSystem | Select-Object TotalVisibleMemorySize,FreePhysicalMemory | Format-List; Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First 8 Name,Id,@{n='MemMB';e={[math]::Round($_.WorkingSet64/1MB)}},CPU | Format-Table; echo '=== DISK ==='; Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | Select-Object DeviceID,@{n='SizeGB';e={[math]::Round($_.Size/1GB,1)}},@{n='FreeGB';e={[math]::Round($_.FreeSpace/1GB,1)}} | Format-Table; echo '=== NETWORK ==='; Get-NetAdapter | Select-Object Name,Status,LinkSpeed | Format-Table; Get-NetAdapterStatistics | Select-Object Name,ReceivedBytes,SentBytes,ReceivedPacketErrors,OutboundDiscardedPackets | Format-Table; Get-NetTCPConnection | Group-Object State | Select-Object Name,Count | Format-Table
```

### B. 远程 Linux（经 SSH）

远端命令用单引号包裹（外层 PowerShell 用双引号），内部避免再出现单引号；`top -bn1` 为批处理模式，不会挂起：

```powershell
ssh -o BatchMode=yes -o ConnectTimeout=5 <user>@<host> "echo === CPU ===; uptime; nproc; top -bn1 | head -n 15; echo === MEMORY ===; free -m; ps aux --sort=-%mem | head -n 8; echo === DISK ===; df -h; df -i; echo === NETWORK ===; ip -s link; ss -s"
```

- `uptime` 给出 1/5/15 分钟平均负载，结合 `nproc` 核数判断 CPU 饱和度；
- 需要 CPU 使用率的时间序列时，可追加执行 `vmstat 1 3`（3 秒采样，独立一条命令）；
- 个别命令不存在（如精简系统无 `ss`）时降级用 `cat /proc/net/dev`、`cat /proc/loadavg` 等 /proc 文件，不要因单命令缺失而放弃整段采集。

### C. 远程 Windows（经 SSH，远端默认 shell 为 PowerShell 时）

```powershell
ssh -o BatchMode=yes -o ConnectTimeout=5 <user>@<host> "echo === CPU ===; Get-CimInstance Win32_Processor | Select-Object Name,NumberOfCores,LoadPercentage | Format-List; echo === MEMORY ===; Get-CimInstance Win32_OperatingSystem | Select-Object TotalVisibleMemorySize,FreePhysicalMemory | Format-List; echo === DISK ===; Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' | Select-Object DeviceID,Size,FreeSpace | Format-Table; echo === NETWORK ===; Get-NetAdapter | Select-Object Name,Status,LinkSpeed | Format-Table; Get-NetTCPConnection | Group-Object State | Select-Object Name,Count | Format-Table"
```

若远端默认 shell 是 cmd，则改为 `ssh <user>@<host> "powershell -NoProfile -Command <上述命令>"`（注意引号转义，必要时拆成多条短命令分别执行）。

## 第三步：判读基线

| 维度 | 关注指标 | 异常参考基线 |
|---|---|---|
| CPU | 使用率 / 负载均值 | 使用率持续 > 80%；Linux 负载均值 > 逻辑核数 |
| 内存 | 可用内存 / 交换区 | 物理内存使用率 > 90%；swap 大量占用且持续换页 |
| 磁盘 | 空间 / inode | 任一分区使用率 > 90%；inode 耗尽（df -i 100%） |
| 网络 | 错误 / 丢包 / 连接状态 | 网卡 errors/discards 非零且增长；TIME_WAIT / CLOSE_WAIT 数量异常庞大 |

- 单次快照只能说明「当前状态」，判断「持续高负载」需要间隔采第二次对比（如 CPU 计数器、`/proc/net/dev` 字节数增量）。
- 指标正常同样是有效证据：可支持「排除资源瓶颈」的结论。

## 第四步：结果沉淀

- 将关键指标（如「host-X CPU 使用率 92%，8 核负载 12.4」「/data 分区使用率 96%」）通过结构化事实保存工具沉淀为 symptom / metric / rejected 类事实，标注设备与采集时间。
- 若发现可复用的采集经验（如某类精简系统的命令降级方案），通过非结构化经验保存工具沉淀。
- 采集失败（SSH 不通、命令超时）时如实记录失败原因，向用户追问替代通道，不要编造数据。
