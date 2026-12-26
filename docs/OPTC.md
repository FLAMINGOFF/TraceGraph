# 用独立 OpTC 场景评估调查结果

评估器只读取本机已导入且经过授权的案件快照。数据集、计划、复核表与评估输出均应存放在仓库外。当前自动化测试用两组人工生成的 eCAR 场景验证算法流程。已完成[两份真实分片的无标签复核](FIELD.md)。尚未完成具备独立人工标签的真实留出评估。

## 设计实验

1. 按完整演练场景划分开发集 dev 和留出集 holdout。每个场景单独建案。先在开发集确定规则版本、窗口、查询种子、预算及抽样个数，在查看留出结果前冻结计划与独立锚点清单。
2. 仅把 ecar、ecar-bro、bro 或 zeek 观测文件导入案件。每个场景至少包含 ecar 数据。演练日程和答案单独保管，不要作为原始观测导入。每次评估会复查来源与 SQLite 索引摘要。跨场景的重复来源、事件 ID 或观测原文摘要会使评估失败。不同导出方式改写了身份和正文时仍需人工排查重叠。
3. 使用 manifest 的 snapshot_id 和 search 返回的规范化 id。下面是结构示例，尖括号字段需替换为本机值。每条查询均使用 UTC 微秒的左闭右开时间窗，query 是各场景内部从零开始的查询序号。

### 本地计划 plan.json

```json
{
  "version": 1,
  "sample_seed": 451,
  "sample_size": 20,
  "scenarios": [
    {
      "id": "A", "split": "dev", "case_id": "ExerciseA",
      "snapshot_id": "<A 的 64 位快照摘要>",
      "queries": [
        {"seed": "<A 的事件 ID>", "start": 1569268000000000, "end": 1569268600000000,
         "direction": "backward", "max_hops": 6, "max_events": 300, "max_edges": 600}
      ]
    },
    {
      "id": "B", "split": "holdout", "case_id": "ExerciseB",
      "snapshot_id": "<B 的 64 位快照摘要>",
      "queries": [
        {"seed": "<B 的事件 ID>", "start": 1569354400000000, "end": 1569355000000000,
         "direction": "backward", "max_hops": 6, "max_events": 300, "max_edges": 600}
      ]
    }
  ]
}
```

### 独立锚点 labels.json

每次查询至少提供一个独立锚点，不能将查询起点计入命中。observable 需要快照中窗口内的可观察事件 ID。unobservable 和 unknown 可使用独立代号，分别代表不可观察和尚不能判定。二者均单列，分母为零时比率记为 null。

```json
{
  "anchors": [
    {"scenario": "A", "query": 0, "event": "<A 的可复核事件 ID>", "status": "observable"},
    {"scenario": "B", "query": 0, "event": "<B 的可复核事件 ID>", "status": "observable"},
    {"scenario": "B", "query": 0, "event": "missing-01", "status": "unobservable"}
  ],
  "reviews": []
}
```

## 生成复核样本并评分

在仓库根目录运行。首次生成的 review.json 必须是新文件，包含本机标识，不要公开。复核人员根据源文件、独立证据和规则判断，将每条 verdict 改为 confirmed、denied 或 unknown。保留无法判断的原因与缺少的证据，可在条目中另加 note，摘要不会回显。保留原锚点以免中途改变计分条件。

```bash
python3 tools/evaluate_optc.py --root /data/cases --plan /data/plan.json --labels /data/labels.json --review-sheet /data/review.json
python3 tools/evaluate_optc.py --root /data/cases --plan /data/plan.json --labels /data/review.json > /data/metrics.json
```

脚本按关系种类分别抽取最多 sample_size 条边。抽样次序由 sample_seed、场景号、查询序号和端点及关系类型共同决定。三个方法的复核样本合并去重，不附方法名。同一条边在不同方法下使用相同人工判定，未复核项保留 unknown。请独立保管冻结计划的 SHA-256，并比对两次结果中的 plan_sha256。脚本不会验证人工真值本身是否可信。

## 比较范围和限制

- time 只为每次文件读取选择同来源、同主机上明确早于读取且结束时间最晚的写入。unversioned 选择同一文件所有可观察的先前写入。两种基线均包含部分写入，并保持生产图的非文件关系。versioned 使用真实快照的时序版本边。基线只在临时数据库构建，不会更新案件图。
- 三种方法共用实际的遍历代码、方向、窗口、严格程度和预算。仅统计窗内事件的锚点覆盖率，窗外上下文单列。每次查询分别记录复核事件量、触发预算的情况、每类关系的抽样量、确认数、否定数与未知率。复核质量用确认数除以确认和否定总数。denied_sampled_links 仅为抽样边中被否定的数量，不能推算为全图误报数。
- 报告保留计划、标签与快照摘要、不可逆的查询引用及计数。复核表和聚合报告分开。不要在计划中将姓名或账号作为数字随机种子。摘要可能关联不同输出，分享前须复核。
- 每次窗口上限 100,000 个事件，基线关系上限 1,000,000 条。超过限制时显式失败，需重新预注册合适的分层窗口。拒绝把少数样本、单个模板或没有完整文件写入证据的结果解释为总体准确率。

## 多随机种子汇总

预先确定多个抽样种子。每次只改变 sample_seed，分别执行上述抽样和复核步骤，保留每次计划、复核表和报告。下例汇总两次输出。

```bash
python3 tools/evaluate_optc.py --summarize /data/metrics-451.json /data/metrics-452.json > /data/summary.json
```

汇总会拒绝重复种子及实验摘要不一致的报告。摘要包含除抽样种子外的计划、独立锚点、解析器与图规则版本。数值给出有效次数、中位数、最小值和最大值。这里的随机性仅来自复核样本抽取，查询结果和锚点命中应保持一致，不能将多次抽样当作多个独立演练。
