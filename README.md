# TraceGraph

本地离线的事件溯源与依赖图调查工作台。用一条已知事件定位可能的上游输入，或追踪后续影响，再回到原始日志逐行核对。仅用于已获授权的离线数据。

![TraceGraph 6.0 测试版，调查时间机与三维指挥中心](docs/figures/command-v6.png)

**6.0.0 桌面测试版** · [6.0 调查指南](docs/V6DESK.md) · [English guide](docs/V6-EN.md) · [使用手册](docs/WORKBENCH.md) · [构建与验证](docs/DESKTOP.md) · [验收记录](PROGRESS.md) · [设计文档](docs/DESIGN.md) · [变更范围](TASKS.md)

面向受信任工作站上的个人与小组。支持中英文、深浅主题、二维图与三维主机图。测试安装包未使用发布者证书签名或 Apple 公证。首次使用建议先打开内置演示，使用真实数据前先阅读[加密与协作边界](docs/TEAM.md)。

在演示案件里运行溯源，按 `Alt+C` 打开[三维调查指挥中心](docs/V6DESK.md)。用调查时间机固定一帧，在另一帧播放后续变化。按 `Alt+W` 打开[证据可靠性](docs/V6CASE.md)，将进程候选边先验调为零，检查哪些路径仍有支持。

6.0 还增加[流式增量构图与分片查询](docs/V6STREAM.md)、[模型准入与公开样本对照](docs/V6MODELS.md)、[取证副本转换与本机推理](docs/V6CASE.md)、[案件保全、告警交接和网关](docs/V6OPS.md)及[安装包回退](docs/V6RELEASE.md)。研究、保全、网关及发布工具均独立运行，适用条件见各自说明。

5.0 新增[补证计划、状态回放、联合复核](docs/V5CASE.md)、[行为基线](docs/V5MODELS.md)与[情报和告警](docs/V5OPS.md)。在演示案件中运行溯源后按 `Alt + W`，选择「补证计划」，调整先验并比较最少要补查哪几类材料。

[分段存储实验](docs/SCALE.md)、[字段保护](docs/PRIVACY.md)、[增量恢复](docs/INCREMENTAL.md)和[网关部署](docs/V5OPS.md)单独运行。**默认不会启用后台网络服务**。

4.0 可查[证据缺口、因果敏感性、报告引用与云资源历史](docs/INSIGHT.md)。试用时打开内置演示，运行溯源后按 `Alt + W`，在「因果敏感性」里改变丢边率，比较同一份证据对不同假设的支持程度。

3.0 增加[分页加密搜索](docs/V3.md)、[历史状态、身份图和竞争假设](docs/HISTORY.md)、证据中心、调查回放、知识问答、跨案聚类、工作流笔记和隐私检查。可按需单独配置[多客户端协作](docs/NETWORK.md)。[研究实验室](docs/RESEARCH.md)提供模型曲线、独立复核与误报分析。

[运行与交接](docs/OPERATIONS.md)介绍快速解锁、双人审批、流式接入、冷备和大图索引。升级前请完整备份案件目录。桌面端可直接比较[13 种模型](docs/V4MODELS.md)。合成集得分不能表示真实事件检出率，真实数据上的可评分比例和压力测试结果见[实测记录](PROGRESS.md)。


[6.0.0 安装包](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51895680299)提供 Apple Silicon、Windows x64 和 Linux x64 测试版，工作流保留 14 天。三端[独立试装](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51896738679)均通过。解压下载的 ZIP，核对[安装文件摘要](PROGRESS.md)。过期后可按[构建说明](docs/DESKTOP.md)重新生成。

## 调查工作流

| 任务 | 操作与边界 |
|---|---|
| 选择来源 | [基础格式](docs/STORAGE.md)包括 EVTX、Sysmon、Auditd、Zeek、Suricata、PCAP 和 OpTC。[扩展接入](docs/CLOUD.md)覆盖 AWS、Azure、GCP、AD、Kubernetes、Docker 和声明式 JSON 字段映射。 |
| 持续更新 | [跟随文件](docs/STREAMING.md)支持本机后台轮询、暂停、续读及轮转识别。可以独立检索按时间分区的 Parquet 文件。 |
| 复核关系 | 使用[路径与规则](docs/ANALYTICS.md)检查候选关系，跨主机时间线展示关联依据。[反事实分析](docs/TEAM.md#反事实分析)可以在副本上去掉观测或重设时钟，复算路径。 |
| 提问与比较 | [调查助手](docs/AI.md)支持当前查询、快照范围检索和双语摘要。[基础模型](docs/MODELS.md)和[扩展模型](docs/V4MODELS.md)为复核排序，并列出无法评分的节点。 |
| 小组交接 | [加密案件](docs/TEAM.md)可添加成员、分派笔记、撤权及离线验签。普通旧案继续按明文管理。签名导出需要单独管理签名密钥。 |
| 检查实测结果 | [OpTC 双样本](docs/FIELD.md)、[查询基准](docs/BENCHMARK.md)、[压缩拓扑](docs/ADJACENCY.md)、[列式检索](docs/STREAMING.md#可复现测量)与[场景评估](docs/OPTC.md)各有不同输入及目标。 |

## 先看一个能复核的例子

工作台首次启动会创建合成案件 `Demo-01`。从 `summary.pdf` 的完整写入出发，向前回溯七跳会得到 10 个节点、9 条边。文件 `stock.csv` 在读取后又被覆盖过，图中应保留读取当时可见的版本。打开严格视图后，从同一起点只剩 1 个节点，因为第一条上游关系仅由同一进程的操作顺序推断。

- 时间线支持搜索事件、主机、进程及对象。双击事件更换起点，单击图节点查看来源与规则。
- 默认隐藏非演示案件中的标识。手动解除遮盖后才能展开本地原文。案件名和搜索框仍显示原值，请使用无敏感信息的案件代号。
- 查询会标记跳数、事件数或边数截断。扩大预算可从同一快照重新计算。时间条件约束图遍历，时间线仍可搜索整个快照。
- 导出前复查索引、来源和行摘要。报告包括 Markdown 摘要、化名证据表、查询记录和校验文件。可限定路径并加选 HTML、PDF、DOCX。精简模式隐去时间、行号和原文摘要，分享前仍须复核。

## 不装桌面端也能运行

在仓库根目录使用 Python 3.11 或更新版本。以下合成示例仅依赖标准库和 SQLite。在 Windows 上可将 `python3` 换为 `py -3.12`。

```bash
python3 -m tracegraph replay --input fixtures/01_backward/events.jsonl --query fixtures/01_backward/query.json
python3 -m tracegraph import --case Lab --source replay fixtures/01_backward/events.jsonl --sqlite-only
python3 -m tracegraph trace --case Lab --seed e5
python3 -m tracegraph trace --case Lab --seed e5 --strict
python3 -m tracegraph trace --case Lab --seed e1 --direction forward
python3 -m tracegraph evidence --case Lab --event e2
```

第一条命令应返回 `e1`、`e2`、`e5`，以及一条版本边、一条进程候选边。`replay` 是基于相对秒的内存验收接口，详细输入、退出码和结果格式见[回放协议](docs/REPLAY.md)。持久化案件的 `--start` 和 `--end` 使用 UTC 微秒，时间窗左闭右开。默认查询最多 6 跳、300 个事件和 600 条边。

```bash
python3 -m tracegraph demo
python3 -m tracegraph cases
python3 -m tracegraph search --case Demo-01 --text summary.pdf
python3 -m tracegraph manifest --case Lab
```

所有命令成功时向标准输出写 JSON。`demo` 返回的 `seed` 可直接传给 `trace --case Demo-01 --seed <seed> --max-hops 7`。`trace` 返回 `run_id` 和 `snapshot_id`，可用以下子命令继续工作。把尖括号内容替换为返回值。

```text
python3 -m tracegraph rerun --case Lab --run <run_id> --snapshot <snapshot_id>
python3 -m tracegraph continue --case Lab --run <run_id> --max-hops 12
python3 -m tracegraph export --case Lab --run <run_id> --to <已有的案件目录外文件夹>
```

命令行默认保存在 `~/.tracegraph/cases`，也可以在子命令后加 `--root` 或设置 `TRACEGRAPH_HOME`。桌面案件保存在应用数据目录下的 `cases`。普通案件目录包含明文证据副本，加密案件运行时也会产生临时明文，请使用受保护的本地磁盘，避免放入同步盘或 Git 仓库。命令行查询返回实际标识，只有 `evidence --show-raw` 会额外输出原始行。

## 数据和证据边界

安装 `python3 -m pip install -r requirements.txt` 后，新导入会额外生成 Parquet 分区，`python3 -m tracegraph reconcile --case Lab` 可用 DuckDB 独立核对。内置演示和 `--sqlite-only` 省略列存。支持 UTF-8 JSONL 及 gzip，可重复指定 `--source ecar 文件`、`--source ecar-bro 文件` 和 `--source bro 文件`。字段映射与冲突处理见[存储说明](docs/STORAGE.md)。

**图中可达不代表内容转移已被证明。** 普通 WRITE 不直接视为全量覆盖。身份不明、冲突写入、时间区间重叠或网络匹配不唯一时保留不确定性。严格视图排除进程内候选边。缺失日志和未申报的时钟偏移仍可能改变推断。系统不会扫描网络、连接被调查主机或执行日志内容。

## 验证

```bash
python3 -m unittest discover -s tests -v
python3 tools/verify_replay.py
python3 -B tools/test_identity.py
```

完整运行含联合身份和索引在内的测试，请先安装 `requirements.txt`、`requirements-ops.txt` 和 `numpy==2.3.5`。建议用独立环境构建安装包，避免把可选的索引实验依赖带入。桌面、冻结引擎及界面验证步骤见[构建说明](docs/DESKTOP.md)。只有合成数据随仓库分发。许可证见 [LICENSE](LICENSE)。
