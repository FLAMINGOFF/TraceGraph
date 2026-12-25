# 离线导入与证据回查

引擎仅接受本机文件，以 UTF-8 JSONL 为输入。普通文本和 gzip 流均可用。先指定来源类型，再读取相应记录。程序不运行日志中的内容，不把日志内的路径当成本机文件名。

## Python 接口

在项目根目录运行，下面的示例仅使用合成数据。临时目录退出时自动清理。

```python
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from tracegraph import graph, store

with TemporaryDirectory() as root:
    report = store.ingest(
        Path(root), "training", [("replay", Path("fixtures/01_backward/events.jsonl"))],
        build_graph=graph.build_graph, rules=graph.RULESET,
    )
    sid = report["snapshot_id"]
    with closing(store.open_snapshot(root, "training", sid)) as db:
        result = graph.trace(db, "e5")
        print(result["links"])
    ref = store.evidence(root, "training", sid, "e2")
    print(ref["line_no"], ref["verified"])
```

这会输出两条关系，原文定位为第 2 行。证据详情含未经脱敏的本地字段，切勿将返回对象整体写入报告或日志。界面导出应使用独立脱敏流程。

## 字段协议 tracegraph.sources/2

| 来源 | 主键与时间 | 处理方式 |
|---|---|---|
| replay | id 在案件中唯一，t 为整秒 | 使用 M1 的对象与实例标识。完整替换、局部写入及读取分别用 replace、partial、read 表示。 |
| ecar | hostname 和 id 联合标识，timestamp_ms 或 timestamp 以毫秒计 | 时间也可为带时区的 ISO 8601 字符串。actorID 与 objectID 提供对象上下文，pid 只展示。 |
| ecar-bro | hostname 及 id 须匹配同一条主机流记录 | 用 bro-id 或 bro_id 建立桥表。记录数量单独统计，不增加流节点。 |
| bro | 需 uid，ts 为 Unix 秒，支持小数 | 使用传感器与原始记录标识区分观测。Zeek JSON 中的 id.orig_h、id.resp_h 以及对应的端口用于保留原点与应答端。原始 TSV 应先在本地转换为 JSONL。 |

每个来源可以包含按记录指定的 offset_us 和非负 uncertainty_us，单位为微秒。写入时保存校正时间及最早、最晚可能时间。校正值由调用方依据独立时钟证据提供。无偏移值时使用原始时钟，不能据此假定不同主机已完成真实校时。两个时间字段冲突、时区不明或精度高于微秒时拒绝记录。原始字节在案件本地保留。

eCAR 事件的实例键由来源域、主机及原标识生成。若缺少事件 ID，则使用来源摘要与行号定位，跨文件不能据此去重。actorID、objectID 为全零 UUID 或不可用标识时保留空值，不用 PID、用户、盘符或路径提供等价关系。主机事件中的用户字段只保存在原始记录中。缺少卷映射时，同一路径的不同写法不自动合并。

| eCAR 对象及动作 | 映射和边界 |
|---|---|
| FILE READ | read，查找可证实的最近可见版本。 |
| FILE REPLACE 或 FILE WRITE 且 properties.full_replace 严格为 true | replace。完整替换标记属于本项目的显式扩展，只有上游能确认覆盖语义时才可设置。 |
| FILE WRITE、APPEND、MODIFY、PARTIAL、TRUNCATE、DELETE、CREATE | partial。使此前的确定版本失效，不尝试还原写入内容。 |
| PROCESS CREATE | create。创建目标实例由 objectID 标识。 |
| FLOW SEND、RECEIVE、RECV | send 或 receive。只有方向明确并且桥接证据唯一时才允许跨主机推导。 |
| 其余 FLOW | flow。记录连接，方向未知。 |
| 未映射对象或动作 | other。仅保留观察，禁止按进程自动连边。 |

网络字段在顶层或 properties 中读取，两个位置冲突则隔离。双方的 src_ip、dest_ip、src_port、dest_port、proto 必须使用一致的连接方向，sensor 必须可确认。真实 OpTC 数据接入前，应抽查各分片的字段、时区、传感器范围和方向，验证桥表是否可按原记录 ID 对齐。

## 快照生命周期

1. 使用短案件 ID，限 1 至 64 位 ASCII 字母、数字、横线或下划线，排除系统保留名称。每个案件有独立写锁。应用数据应置于可信的本地私有目录。
2. 输入按原始字节计算 SHA-256，存入案件自己的 sources 目录。输入符号链接和多成员归档格式不予导入。单行最多 8 MiB，默认压缩前后各有 4 GiB 的累计案件预算。超限会停止本轮发布。预算可用 max_bytes 调节。
3. 每 10,000 行将事件、行坐标、摘要和下一行偏移在同一事务内提交。崩溃后重新提交相同文件清单和配置，恢复已完成分片。gzip 的随机定位可能需要重新解压前缀。未完成的检查点与证据副本留在本地，不自动删除用户原件。
4. 相同来源重复导入沿用快照。追加新来源时，从上一个已验证索引复制规范化记录，再处理新来源。按规范 JSON 比较重复事件，异内容同键将整个冲突组撤出关系图，保留全部原始坐标。争议写入保留为阻断标记，读取不能越过它关联更旧版本。冲突不会追溯修改旧快照。
5. 重新生成图、双向索引和可选列存。校验计数和数据库后再用同一文件系统内的原子重命名更新 HEAD。解析、建图或写盘失败不会使先前的快照消失。历史快照会占用额外磁盘空间。
6. manifest 记录来源文件摘要、解析器、规则版本、计数、时间范围、错误分布和产物摘要。行数应等于新增、重复、冲突、隔离、桥接五类之和。桥接数统计原始关联行，图中仅使用去重后的映射。空行作为无效记录隔离。
7. 查询使用不可变快照 ID，连接为只读。原文回查重新计算文件及行摘要，关联桥表的行摘要也需通过验证。发生变化时 verified 为 false 且不返回原文。该检查以本机案件目录和清单可信为前提，不替代独立保管的数字取证移交记录。

## 列存对账

安装 PyArrow 25.0.1 时，默认同时创建按 UTC 日期和主机散列桶分区的 Parquet 数据集。显式传入 parquet=False 可仅用标准库与 SQLite。对已创建列存的快照，安装 DuckDB 1.4.4 后可调用 store.scan_parquet(root, case_id, sid) 先比对列存文件摘要，再将各动作行数与 manifest 的 operations 核对。DuckDB 不参与单条事件的邻接查询。

## 回归测试

```bash
python3 -m unittest discover -s tests -p test_store.py -v
```

覆盖 50 条合成证据回查、重复导入、冲突撤销、失败回滚、断点续导、时间字段、符号链接、解压上限、跨案件隔离和列存对账。缺少列存依赖时，相关测试明确显示跳过。完整 OpTC 分片与独立留出实验仍需另行验证。

## 外部小样本检查

单独读取 [OpTC Data Analysis Challenge](https://github.com/brbickel/ecar-challenge) 的 `data.json` 第 1 至 100 行。项目说明将其标为 OpTC 主机侧 eCAR 片段。来源文件的 Git blob 为 `25279a41030981ead9bf6134432aa6112429eb82`。使用的 56,292 字节切片 SHA-256 为 `bbfad36f73cd7ef18c9a59f1537f165dfd30a4b8ded513096a3ad3f652125daf`。本仓库没有复制任何该来源的日志或案件数据。

以 `--source ecar` 导入后，100 条原文摘要及行号均可回查。无重复、冲突或拒收。SQLite 和 DuckDB 均统计到 67 条 flow、21 条 partial、12 条 other。只有这些记录的解析、归类和存储得到验证。other 未启用动作规则，flow 未辨认方向，partial 未提升为完整覆盖。没有用该切片评估事件关联准确率或归因能力。
