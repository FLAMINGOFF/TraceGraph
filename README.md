# TraceGraph

本地离线的事件溯源与依赖图调查工作台。用一条已知事件定位可能的上游输入，或追踪后续影响，再回到原始日志逐行核对。仅用于已获授权的离线数据。

![TraceGraph 桌面工作台实测画面，合成案件 Demo-01](docs/figures/desktop-demo.png)

**0.1.0 研究预览版** · [桌面构建与验证](docs/DESKTOP.md) · [实测进度](PROGRESS.md) · [原始设计](docs/DESIGN.md) · [查询基准](docs/BENCHMARK.md) · [故障实验](docs/EVALUATION.md)

## 先看一个能复核的例子

工作台首次启动会创建合成案件 `Demo-01`。从 `summary.pdf` 的完整写入出发，向前回溯七跳会得到 10 个节点、9 条边。文件 `stock.csv` 在读取后又被覆盖过，图中应保留读取当时可见的版本。打开严格视图后，从同一起点只剩 1 个节点，因为第一条上游关系仅由同一进程的操作顺序推断。

- 时间线支持搜索事件、主机、进程及对象。双击事件更换起点，单击图节点查看来源与规则。
- 默认隐藏非演示案件中的标识。手动解除遮盖后才能展开本地原文。案件名和搜索框仍显示原值，请使用无敏感信息的案件代号。
- 查询会标记跳数、事件数或边数截断。扩大预算可从同一快照重新计算。时间条件约束图遍历，时间线仍可搜索整个快照。
- 导出前复查索引、来源和行摘要。报告包括 Markdown 摘要、化名证据表、查询记录和校验文件。报告保留时间、摘要及行号，分享前仍须复核。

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

命令行默认保存在 `~/.tracegraph/cases`，也可以在子命令后加 `--root` 或设置 `TRACEGRAPH_HOME`。桌面案件保存在应用数据目录下的 `cases`。案件目录包含明文证据副本，请使用受保护的本地磁盘，避免放入同步盘或 Git 仓库。命令行查询返回实际标识，只有 `evidence --show-raw` 会额外输出原始行。

## 数据和证据边界

安装 `python3 -m pip install -r requirements.txt` 后，新导入会额外生成 Parquet 分区，`python3 -m tracegraph reconcile --case Lab` 可用 DuckDB 独立核对。内置演示和 `--sqlite-only` 省略列存。支持 UTF-8 JSONL 及 gzip，可重复指定 `--source ecar 文件`、`--source ecar-bro 文件` 和 `--source bro 文件`。字段映射与冲突处理见[存储说明](docs/STORAGE.md)。

**图中可达不代表内容转移已被证明。** 普通 WRITE 不直接视为全量覆盖。身份不明、冲突写入、时间区间重叠或网络匹配不唯一时保留不确定性。严格视图排除进程内候选边。缺失日志和未申报的时钟偏移仍可能改变推断。系统不会扫描网络、连接被调查主机或执行日志内容。

## 验证

```bash
python3 -m unittest discover -s tests -v
python3 tools/verify_replay.py
python3 -B tools/test_identity.py
```

完整列存测试需要 `requirements.txt`。桌面、冻结引擎及界面验证步骤见[构建说明](docs/DESKTOP.md)。只有合成数据随仓库分发。许可证见 [LICENSE](LICENSE)。
