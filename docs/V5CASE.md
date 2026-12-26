# 5.0 补证、历史重建和联合复核

这三项功能在已保存的溯源查询上运行。使用演示时先打开 Demo-01，执行一次溯源，再进入工作台。源码命令示例适用于 macOS 和 Linux，在新建的私有案件目录操作。旧版 `insight --section all` 仍只返回四种旧分析，新增功能需分别调用。

```sh
export TRACEGRAPH_HOME="$(mktemp -d)"
seed=$(python3 -m tracegraph demo | python3 -c 'import json,sys; print(json.load(sys.stdin)["seed"])')
run=$(python3 -m tracegraph trace --case Demo-01 --seed "$seed" --max-hops 7 | python3 -c 'import json,sys; print(json.load(sys.stdin)["run_id"])')
python3 -m tracegraph insight --case Demo-01 --run "$run" --section plan --prior .5
python3 -m tracegraph insight --case Demo-01 --run "$run" --section machine
python3 -m tracegraph insight --case Demo-01 --run "$run" --section panel --question '时间线 host=OPS-02'
```

## 补证计划

先按[证据质量与场景模型](INSIGHT.md)收集当前查询的缺口、时间重叠、候选边和范围限制。所有查询均需核对原件。计划把问题归为若干类别，在最多八类核查方案中按集合大小逐层枚举。能覆盖全部已识别问题类别的最小集合可能有多个，优先采用联合期望信息增益最大的方案。相同时按代号排序。每项时间范围是复核起点，仍可能需要更早的记录。展示引用最多八条。范围受限时，“最小”只适用于已枚举问题。

设证据连续性的模型支持度为 p。另两种解释分配剩余权重，冲突权重为 (1−p) × (冲突数量+1) / (冲突数量+缺口数量+2)，观测缺失分得其余部分。三种解释是教学用的互斥情景，实务上缺失和冲突可以同时存在。对每类核查，`conditions` 是三种情景下得到佐证的假定概率。以二为底计算熵，扣除所有核查结果下的加权剩余熵得到信息增益。假定核查结果在给定情景时条件独立，实际来源相依时可能高估收益。敏感范围在原始 p 和上下 0.10 处重算。参数不能代表攻击概率。

`witness` 使用广度优先搜索，在当前查询方向上选取最短距离最远的一个端点，并返回到该端点的最短路径。演示图中有四条路径关系仅依赖进程内顺序。即使可达，也不能证明存在内容转移。面板不会向图内添加假设记录。

## 时间重建

读取同一快照中落在查询时间窗的所有主机，范围可以大于当前图。A 为 `--compare-at`，B 为 `--at`，均为 UTC 微秒且 A ≤ B。默认比较首末记录的区间上界。只有整个误差区间已结束的记录才能进入帧。重叠的修改、跨越截止点的修改、冲突写入和不一致的进程生命周期会留下待核状态。文件版本号只计算窗口中的明确替换。组成员与目录变化是日志记录，云授权请求不能用来判定生效权限。

最多选择最新 2,000 条记录，文本预算 2,000,000 字符，最多展示 128 条对象轨道、每轨 64 项变化、180 帧。采样保留首尾并标出受限状态。截断、未覆盖的历史、事件缺失都可能使状态不完整。不同来源和范围独立归组。掩码代号由查询和对象标识导出，允许在同一播放过程中对照，这些代号不能作为匿名化保证。

## 九个调查角色

时间线、原件、依赖图、身份、云审计、竞争解释、反证、隐私和报告分别运行确定性分析。交叉检查会比较保留和排除进程候选边时的可达观测。从原件复核引用行及映射摘要，按[云端分析所用上限](INSIGHT.md)约束读取。未核验的引用仍需独立检查。报告只用结构化结果和当前图的引用序号，不复述日志、问题、草稿或模型自由文本。隐私检查只覆盖若干常见格式，不能保证发现所有敏感项。报告的 `audit` 是复现摘要，单独保留原问题、草稿、查询及配置才能重算。重复运行可对照摘要。不同模型响应或相对日期可能改变结果。

默认离线运行。解除遮盖且明确选择 `--model` 后，`panel` 仅向回环接口提交主题和汇总计数。原来的 `agent` 仍按旧约定发送用户问题。环境变量 `TRACEGRAPH_AGENT_MODELS` 以逗号分隔，最多按顺序请求三个本机服务，例如 `mlx:local-a,deepseek:local-b,glm:local-c`。替换为实际部署的模型标识。兼容接口只用 127.0.0.1 和 `/v1/chat/completions`，端口分别由 `TRACEGRAPH_MLX_PORT`、`TRACEGRAPH_DEEPSEEK_PORT`、`TRACEGRAPH_GLM_PORT` 或 `TRACEGRAPH_OPENAI_PORT` 指定，默认 8080。Ollama 使用固定的 11434。请确认服务本身没有外发配置。

`TRACEGRAPH_AGENT_BYTES` 限制提交的用户部分，默认最多 8,192 字节。顺序推理、输出上限 96 个词元和响应读取预算约束客户端资源。模型权重和推理服务显存需由部署方管理。只允许一致的分类与排序建议，不能扩大查询范围或运行工具。分类分歧、不可用、越界输出都保留本地处理。九个角色没有各自启动一个模型进程。试验使用模拟推理结果，没有验证真实模型权重。

## 只读取证工具

从可信私有卷读取已授权的离线副本。仅支持普通文件，避免源文件所在目录被其他程序改写。请单独保管原件和可信采集摘要。摘要和代号仍可能具有可链接性，不应发布。先准备空目录，输出文件不得覆盖原有内容。

```sh
python3 -m tracegraph.forensics disk /private/image.dd --sector 512
python3 -m tracegraph.forensics vm /private/after.raw --before /private/before.raw
python3 -m tracegraph.forensics hive /private/later.regf --before /private/earlier.regf
python3 -m tracegraph.forensics memory /private/procs.json --before /private/old.json
python3 -m tracegraph.forensics revisions /private/history.json --revision 2 --recover /private/review.bin
```

- 磁盘和虚拟机输入为已扁平化的 RAW 或 DD 副本，扇区 512 或 4,096 字节。核对主 MBR 分区范围或 [GPT 主表](https://uefi.org/specs/UEFI/2.11/05_GUID_Partition_Table_Format.html)的头、条目数组校验和与边界。不会挂载、解密、解释文件系统或遍历虚拟机增量容器。比较使用相同偏移的块，默认 1 MiB。差异以连续块段呈现，不直接推断文件变化。
- [REGF](https://github.com/libyal/libregf/blob/main/documentation/Windows%20NT%20Registry%20File%20%28REGF%29%20format.asciidoc) 仅读取一致副本中从根可达的 NK 键元数据，支持版本 1.2 以来常见键结构。保留路径摘要、原生 100 纳秒时间值、子键和数值计数。没有解码值内容或回放事务。变化不能精确定位到某个值。限制为 2 GiB 数据区、每区块 32 MiB、100,000 个键。结构检查不构成完整 hive 有效性验证。
- 内存分析接收已导出的扁平 JSON 进程表，最多 32 MiB、100,000 条。每项含整数 `PID`、字符串 `ImageFileName` 和带时区 ISO 8601 `CreateTime`，可含同格式的 `ExitTime`。仅比较同一主机同一启动期内的清单，以 PID 和创建时间组合区分实例。缺项仅表示后一次导出未列出。不会读取内存转储内容。
- 文件重建接受分析员已核对的 JSON 数组。每项含绝对字节偏移 `offset`、移除字节数 `remove`、标准 Base64 插入内容 `insert_b64` 及本次修改后整个文件的 `sha256`。从空文件开始逐条应用，第一项提供完整起始内容。全部版本校验成功后才允许将选定版本保存为新建的 `.bin`。版本序号从 1 开始，默认最后一项。清单限 32 MiB，每版 16 MiB，最多 128 版，合计处理 256 MiB。未采集的数据无法凭空恢复。

### 把元数据放入时间轴

比较文件应来自同一授权主机和同一对象。下面的主机、范围和采集时间需按真实来源指定。只导入采集时间上的观察，不虚构发生变化的具体时刻。大批差异最多输出前 512 项及受限标记，保留原始报告。映射导入后再运行溯源和时间重建。案件会保留投影行，源镜像由保管人另行保存。

```sh
umask 077
python3 -m tracegraph.forensics map > /private/mapping.json
python3 -m tracegraph.forensics memory /private/procs.json --events --host HostA --scope BootA --time-us 1773828008500000 > /private/observations.jsonl
python3 -m tracegraph import --case Inventory --source plugin /private/observations.jsonl --plugin /private/mapping.json
python3 -m unittest discover -s tests -p test_v5case.py -v
```

回归使用合成块、最小化 hive、进程清单和显式文件片段。尚未验证生产虚拟机或 Windows 真实镜像。
