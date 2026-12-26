# 多源调查与跨主机时间线

所有输入来自分析员选择的本地文件。导入程序不访问租户、容器守护进程或域控制器。先在获授权的环境中导出所需记录。案件会保留原始字节供复核，使用真实导出前请先决定是否脱敏、是否创建加密案件。下面的例子只使用合成数据。

## 用两条记录验证关联

在已安装 TraceGraph 的环境中，使用空的测试目录。将以下记录分别保存为 `audit.jsonl` 和 `pod.jsonl`，每个文件末尾保留换行。

```json
{"cluster":"lab","hostname":"api","stageTimestamp":"2026-01-01T00:00:00Z","auditID":"req1","stage":"ResponseComplete","verb":"get","objectRef":{"resource":"pods","namespace":"dev","uid":"p51"}}
```

```json
{"cluster":"lab","observedAt":"2026-01-01T00:00:03Z","object":{"kind":"Pod","metadata":{"uid":"p51","namespace":"dev","resourceVersion":"100"},"spec":{"nodeName":"node-b"},"status":{"phase":"Running"}}}
```

```sh
python3 -m tracegraph import --case PodReview --source k8s-audit audit.jsonl --source k8s-pod pod.jsonl
python3 -m tracegraph timeline --case PodReview --limit 100
```

输出应包含主机 `api` 和 `node-b` 上的两条记录，以及一条 `basis=resource`、`order=before` 的候选关联。两条事件都提到同一集群中的 Pod UID。仅靠这次读取和稍后的快照无法确认读取触发了状态变化。将其中一条记录的 `cluster` 改为另一个集群，使用新案件导入就不会得到这条关联。

## 支持哪些导出

每行一个 JSON 对象。请先将批量封装中的数组展开成单条记录，保留原始导出以便对照。下表描述本地读取器所用的字段子集。每个标签都可以作为 `--source` 的第一个参数。

| 标签 | 输入与时间 | 归并依据与局限 |
| --- | --- | --- |
| `guardduty` | [Finding](https://docs.aws.amazon.com/guardduty/latest/APIReference/API_Finding.html) 或 EventBridge 的 `detail`，优先读取 `updatedAt`，其次 `createdAt`、封装时间 | `accountId` 内读取实例 ID 和 `accessKeyDetails.principalId`，同一 finding 的不同时刻分别保存。与 `cloudtrail` 共享账户范围。CloudTrail 明示调用账户和接收账户不一致时省略主体关联。 |
| `aws-vpc` | [VPC Flow Logs](https://docs.aws.amazon.com/vpc/latest/userguide/flow-log-records.html) 默认 v2 顺序、空白分隔的 14 列无表头文本，或同名 JSON 字段 | `account-id` 范围的 `interface-id`。`start` 至 `end` 覆盖结束秒。`NODATA`、`SKIPDATA` 为状态观察，不能证明发生了连接。 |
| `entra` | [signIn](https://learn.microsoft.com/en-us/graph/api/resources/signin) 对象、`properties` 或常见 SigninLogs 字段，读取 `createdDateTime`、`time` 或 `TimeGenerated` | `tenantId` 或 `AADTenantId` 内的 `userId`、`correlationId`、`resourceId`。未提供结果码的记录标为 `SIGN_IN`。没有租户的 Graph 导出不做身份关联。 |
| `defender` | [Defender 告警](https://learn.microsoft.com/en-us/defender-endpoint/api/alerts) 或 `properties`，读取 `alertCreationTime`、`createdDateTime`、`TimeGenerated` 或 `time` | `aadTenantId` 或 `tenantId` 内的 `accountObjectId`、`resourceId`。与 `entra`、活动日志 `azure` 共用租户范围。告警生成时间可能晚于被观察行为。 |
| `gcp-vpc` | [VPC 流日志](https://docs.cloud.google.com/vpc/docs/about-flow-logs-records) 的 `jsonPayload.connection`，读取 `start_time` 至 `end_time` | `reporter` 为 SRC 或 DEST 时取相应机器。日志项目与实例项目一致且有可用区域时，生成完整实例资源路径，可与 `gcp` 审计记录精确匹配。 |
| `k8s-audit` | [Kubernetes 审计](https://kubernetes.io/docs/reference/config-api/apiserver-audit.v1/) 的 `stageTimestamp` 或 `requestReceivedTimestamp` | 外层 `cluster` 中的 `user.uid`、`objectRef.uid` 和 `auditID`。同一请求的不同阶段分别保留。 |
| `k8s-pod` | [Pod](https://kubernetes.io/docs/concepts/workloads/pods/pod-lifecycle/) 或 watch 的 `object`，须有 `metadata.uid` | `observedAt` 或 `timestamp` 缺失时只记录启动或创建的时间锚点。此时 `phase` 仅代表快照中看到的状态。 |
| `docker` | 单条 Docker 事件，读取 `Action`、`Actor.ID` 和 `timeNano` 或 `time` | 同时提供集群和 `Actor.Attributes` 中的 `io.kubernetes.pod.uid` 时可关联 Pod。独立容器使用 `hostname`、`nodeName` 或 `daemonId` 限定范围。 |
| `ad` | [Windows 安全审计](https://learn.microsoft.com/en-us/windows/security/threat-protection/auditing/event-4720) 的 EVTX 文件或事件 JSONL，须为 `Microsoft-Windows-Security-Auditing` | 识别登录、账户管理、组成员变动、锁定、Kerberos 请求和 5136 等记录。在可解析的域 SID 前缀内按完整 SID 关联。登录和 4768 取目标 SID，其他记录取操作者 SID。 |
| `plugin` | 下方的 JSONL 声明式映射 | 同一插件名称、同一范围、同字段值。 |

若导出缺少主机，部分读取器会退回租户、集群或来源标识。时间线中的 `hosts` 因而可能包含逻辑来源。`cluster`、`hostname`、`observedAt` 等常由导出工具附加。仅在有依据时提供这些值。请勿把多个环境的未知值统一填成一个默认值。

## 声明式插件

将以下映射保存为 `fields.json`。配置仅选择字段路径，不执行代码、表达式、网络请求或模板。

```json
{
  "name": "local",
  "time_format": "iso",
  "fields": {
    "time": "event.ts", "action": "operation", "host": "server",
    "scope": "org", "id": "uid", "principal": "user", "resource": "asset"
  }
}
```

对应 `app.jsonl` 中的一行可以是

```json
{"event":{"ts":"2026-01-01T00:00:00Z"},"operation":"read","server":"node-b","org":"lab","uid":"r1","user":"u1","asset":"f1"}
```

```sh
python3 -m tracegraph import --case AppReview --source plugin app.jsonl --plugin fields.json
python3 -m tracegraph timeline --case AppReview
```

映射至少包含 `time`、`action`、`host`，另可选 `scope`、`id`、`principal`、`resource`、`request`。`name` 由英文字母开头，最多 48 个字母、数字、下划线或短横线。字段路径为最多八层的点分对象键，每段允许字母、数字、`_`、`-`、`@`，不支持数组下标。时间格式支持带时区的 `iso` 和 Unix 整数 `s`、`ms`、`us`。映射随来源写入快照，重放使用当时的配置。切换字段含义时请更换插件名避免混用。

## 复核候选关联

- `timeline --case CASE --snapshot SNAPSHOT --seed EVENT_ID` 聚焦一条已知事件、直接共享范围与字段值的事件，以及已有网络边的直接邻居。旧快照若无实体索引，只能按网络邻接聚焦。
- `--start` 与 `--end` 使用 UTC Unix 微秒。只要事件的不确定区间与左闭右开窗口相交就会入选。`boundary` 标出跨越边界的记录。`before` 要求前一事件上界严格早于下一事件下界，其余情况保留 `overlap`。
- `principal`、`resource`、`request` 分别按完全相同的范围和字段值匹配。缺失值、常见占位符和全零 GUID 不参与归并。账号显示名、相同 IP 或时间相近都不能单独确立身份。
- `--limit` 范围 1 至 1000，默认 300。按 `t,id` 排序，固定 `--snapshot`，再把 `next_offset` 传给 `--offset` 翻页。`matches` 仅涉及本页，普通视图连接同键的相邻记录，焦点事件在页内时按该键连接到它。结果无法表达跨页的完整关系。
- `network` 来自已有的网络边。所有候选都标为 `candidate=true`，经 `source_id` 和 `line_no` 回到证据。查询不会写入因果图。提取对象标识和共享键只提供调查线索，不能据此认定具体责任人。

本地 Sigma 子集可按这些来源过滤，也支持 `aws`、`windows`、`kubernetes` 的组合来源和 `scope`、`principal`、`resource`、`request`、`namespace`、`phase`、`stage` 等已提取字段。例如下面的规则可以复核开头那条合成审计事件。

```yaml
title: Review synthetic events
logsource:
  product: kubernetes
detection:
  sel:
    namespace: dev
    stage: ResponseComplete
  condition: sel
```

连续跟随与大规模列式检索见 [STREAMING.md](STREAMING.md)。
