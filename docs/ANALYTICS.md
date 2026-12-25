# 离线规则、调查路径与实验性排序

工作台把调查路径、复核优先级和证据明细分开。路径只取自当前查询中已经存在的边。每次分析会重新执行原查询，核对固定快照下的结果摘要。切换规则或模型不会添加图边、改写原文、改变严格视图或将候选关系升级为事实。

## 运行一次分析

```bash
python3 -m tracegraph import --case Example --source replay fixtures/01_backward/events.jsonl --sqlite-only
python3 -m tracegraph trace --case Example --seed e5
python3 -m tracegraph scan --case Example --limit 500
```

将第二条命令返回的 `run_id` 代入下面的命令。没有规则文件时使用内置规则。第三条命令按事件时间和 ID 搜索整个快照，能找到不在当前图内的孤立事件。`next_offset` 不为空时，将其传入下一页的 `--offset`，并固定同一个 `--snapshot`。扫描每页最多返回 2,048 条命中，全部保留同一事件的命中结果。

```text
python3 -m tracegraph analyze --case Example --run <run_id> --gnn
python3 -m tracegraph analyze --case Example --run <run_id> --rules review.yml --anchors clocks.json
```

自定义 YAML 依赖 PyYAML。`review.yml` 可以使用以下完整的本地示例，命中 `e2`，忽略其他进程读取的记录。

```yaml
title: Review file reads by the selected instance
id: review-reads
level: low
logsource:
  product: replay
detection:
  selection:
    op: read
    actor: B
  condition: selection
```

原始事件 ID 和用户输入的规则标题会出现在本地分析结果。避免将真实身份写入规则标题或 ID。界面解除遮盖后才适合核对含原始路径的自定义条件。

## 规则适用范围

实现 [Sigma 规则规范](https://sigmahq.io/sigma-specification/specification/sigma-rules-specification.html) 的有限子集。传入 YAML 将替换此次调用的内置规则。本地输入最多 65,536 个字符、32 份文档，禁用别名、锚点和自定义标签，限制深度、节点数与单个条件长度。未知匹配字段、未引用选择器、无效运算符、通配值及正则表达式会报错。分析过程不执行表达式代码。

- 必需字段为 `title`、`logsource.product` 和 `detection.condition`，并至少提供一个选择器。受支持产品包括 windows、sysmon、evtx、linux、auditd、zeek、suricata、pcap、aws、cloudtrail、azure、gcp、ecar、bro、replay。可限定 `service` 为 security、sysmon 或 auditd。可限定 `category` 为 process_creation、file_event 或 network_connection。
- 选择器映射内各字段都必须匹配，映射列表表示任选其一。默认不区分大小写，值列表表示任选其一。支持 `contains`、`startswith`、`endswith`、`all` 和布尔值 `exists`。支持 `and`、`or`、`not`、括号、`1 of them`、`all of them` 及选择器名前缀，例如 `1 of select_*`。逻辑顺序为非、与、或。请将 YAML 中容易转换成布尔值或日期的文本加引号。
- 只检查归一化字段。常用字段有 `op`、`kind`、`host`、`object`、`actor`、`EventID`、`Channel`、`Image`、`ParentImage`、`TargetFilename`、`ProcessId`、`SourceIp`、`DestinationPort`、`event_type` 和 `signature`。缺失字段的普通比较为假，条件中的 `not` 会反转这个布尔值。若需排除缺失项，显式加入 `字段|exists: true`。完整列表见 [匹配器](../tracegraph/analytics_sigma.py)。
- `tags` 中格式正确的 `attack.tNNNN` 或 `attack.tNNNN.NNN` 只作为关联标记展示。用户提供的编号未经在线验证。内置 Windows Security 规则将 [1102](https://learn.microsoft.com/windows/security/threat-protection/auditing/event-1102) 标为 [T1685.005](https://attack.mitre.org/techniques/T1685/005/)，将 [4698](https://learn.microsoft.com/en-us/previous-versions/windows/it-pro/windows-10/security/threat-protection/auditing/event-4698) 标为 [T1053.005](https://attack.mitre.org/techniques/T1053/005/)。合法管理活动同样可能触发规则。eCAR 出站记录仅作信息提示，Suricata 告警单列复核，二者均不自动映射攻击技术。

## 如何解读路径和分数

按时间顺序动态规划，从起点到每个可达末端保留一条最低边分数尽可能高的路径。同分时在当前节点优先保留较少的候选边，再保留较长路径。返回前 24 条、末端总量和截断标志。窗口外上下文可以出现在证据表中，不参与路径扩张。出现候选边时整条路径均需视作候选。查询边界、缺失和截断都可能导致可见末端与真实起点不同。

| 边的依据 | 初始复核分 |
| --- | ---: |
| 已满足版本规则的读写 | 90 |
| 进程实例创建关系 | 85 |
| 唯一网络观测匹配 | 80 |
| 同进程相邻操作候选 | 40 |

任一端存在非零时间区间扣 10 分。任一端有未判定项再扣 15 分。路径得分取整条链的最低值。分值反映规则预设的复核顺序，不具备统计概率含义。

事件优先级使用另一套加分规则。取每个事件最高级别的规则命中，分别加 5、15、30、50 或 65 分。使用图内最早时间下界之前的最近 4,096 条记录，排除时间上界越过截点的样本。同类型来源至少有 50 个样本、动作平滑频率低于 2% 时加 25 分。同一主机、同一来源和同一进程实例在 1 秒内的第 10 条及之后记录加 20 分。图内度数至少 4 加 10 分，含未判定项加 10 分。可选模型新奇度至少 80 再加 15 分。总分不超过 100。基线只代表当前案件此前观察到的活动，调查时间窗和缺失记录都会影响排序。

图分组将同一主机、来源、执行实例和动作的一秒内记录合并展示。未知执行实例保持独立。每个分组保留成员事件 ID，每种关系保留指向原始链接的全部下标。单独的大规模邻接索引实验见 [压缩索引](ADJACENCY.md)。

## 时间校正建议

`clocks.json` 仅接受同一时钟来源的 1 到 64 组 UTC 微秒值。参考时间必须来自分析员独立确认的锚点。

```json
[{"observed_us":1000000,"reference_us":1000100},{"observed_us":2000000,"reference_us":2000120}]
```

计算参考时间减去观测时间的中位数，偶数时向下取整。示例建议加 110 微秒，最大残差为 10 微秒。单个锚点只能估计偏移，零残差不能证明时钟精确。当前方法无法拟合漂移或校正错误锚点。校正参数仅在分析员明确选择后用于下一批导入。建议保留原始快照，使用独立案件比较校正前后的冲突和关系。

## 图神经网络实验

`--gnn` 在本地训练一次小型有向图神经网络。每个节点只能看到入邻居与出邻居的动作独热向量均值。分别聚合两个方向后，使用 10 维双曲正切隐层和 softmax 分类头预测自身被遮盖的操作类别。训练语料是七组确定的合成局部序列，固定随机种子，训练 60 轮。图中缺少可用邻居或动作未纳入模型时拒绝评分。新奇度为 100 乘以一减去实际类别的预测权重。模型不会训练于用户日志，不参与证据分级。

```bash
python3 tools/evaluate_gnn.py
python3 -m unittest discover -s tests -p test_analytics.py -v
```

独立生成器使用种子 100 到 109，每个生成 50 个具有可变深度和旁支的图。每图交换两个不同的动作标签，保持动作频数与拓扑不变。每种方法只能返回前两个待复核节点。总计 1,000 个被交换节点，模型找回 933 个，单种子中位数 93/100，范围 90 至 96。按低频动作排序找回 86 个，单种子中位数 8.5/100，范围 5 至 11。未修改图中 13,876 个节点没有超过或达到新奇度 80 的节点。

这些图和训练序列共享局部模式，交换类别的实验也特别有利于上下文预测。结果只检验结构变化敏感度，不能用于推断已知攻击召回率、真实业务误报率或 OpTC 表现。
