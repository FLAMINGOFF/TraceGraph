# V6 流处理、分片查询与主备演练

默认桌面与离线回放均不启动网络服务。以下命令由操作者单独执行。使用专用私有卷和获授权的数据。测试脚本只处理临时合成数据。流式队列、原始分段、案件快照和 PostgreSQL 协调表各有独立的持久化边界。

## 5.1　从队列到可检索快照

以下 Bash 命令演示本地回放。`--late-us` 默认为 5,000,000，示例设置为 0。首次打开后，主题、案件、事件类型、插件和迟到容忍度必须保持一致。旧队列将在首次打开时初始化计数器，历史主体尾部在首次触及时重建。升级之前应备份。升级后请勿再用旧版本写入同一队列。

```bash
set -euo pipefail
umask 077
D=$(mktemp -d)
Q=(--spool "$D/q" --case Lab --topic lab --kind replay --late-us 0)
python -m tracegraph.stream enqueue "${Q[@]}" < fixtures/01_backward/events.jsonl
python -m tracegraph.stream publish "${Q[@]}" --root "$D/cases"
python -m tracegraph.stream status "${Q[@]}"
python tools/stream_dashboard.py "$D/q" "$D/status.html"
python -m unittest discover -s tests -p test_v6stream.py -v
```

在浏览器打开输出 HTML。需要跟踪一段时间时，另选新文件并加 `--updates 60 --interval 3`。页面只显示汇总数字、时间水位、最近 60 个采样间隔的入队速率和背压状态，不提供脚本、外部资源、事件字段或网络监听。最后一帧停止刷新。进程中途退出会保留旧页面，以 UTC 采样时间为准。自定义 `--capacity` 时看板和接收命令须用相同值。

[配置专用 Kafka 客户端](OPERATIONS.md)之后，可显式交替执行接收和发布。

```bash
python -m tracegraph.stream run --spool /private/tg/q --case Lab --topic lab --kind replay \
  --root /private/tg/cases --broker-config /private/broker.json \
  --seconds 600 --interval 10 --late-us 5000000 --capacity 20000
```

- 每轮取数目标在 128 至 4,096 之间动态调整，实际批量还受剩余条数和字节预算限制。SQLite WAL 事务成功后同步一次提交本批每个分区已持久化的末偏移加一。提交失败重启可重复投递。每轮关闭消费会话，未持久化的尾部由代理重新投递。每轮重新加入消费组有成本。`--seconds` 控制启动新一轮的期限，收尾和快照构建可能继续运行。
- 默认上限为 20,000 条或 128 MiB 待发布正文。压力值取两者占比的较大值。水位取各已见分区最大事件时间的最小值再减容忍度。空闲分区可能拖住水位。当队列满且无法发布时，`run` 返回 `watermark_blocked`。检查上游、磁盘和时钟。仅当确定应结束当前窗口时，手动调用 `publish --drain`。不会自动跳过阻塞分区。
- 预览按数据类型、主机和主体保存序列尾部。新批次按区间起点排序，再续接已持久化的尾部。区间重叠时撤销不成立的候选关系。比尾部更早的事件使该主体重排。`candidate_links` 是队列预览，不能作为已证实的因果边。消息内容发布后清空，偏移摘要和预览仍占用磁盘。
- 正式图使用[既有判定规则](../tracegraph/graph.py)。在同解析器、同规则、父证据仍存在的前提下，对增删事件或新增冲突写入所在的完整主机与数据类型组合重算。其余组合从已校验的父快照复制。首次发布、跨主机流量或桥接、无法安全看到父快照等情况走完整构图。`projection` 返回实际模式与复用行数。新快照仍要生成完整 SQLite 与配置启用的 Parquet，并校验父证据。此优化不消除全量文件写入和扫描。
- `publish` 先持久化最大队列序号、时间截点、目标根目录摘要及有序批次摘要。若在快照成功与队列确认之间退出，再用同一路径运行即可恢复。恢复先发布原批次，新到的迟到行留给下一批。摘要不符、偏移内容冲突或目标改变都会阻止确认。`resumed` 统计已完成的恢复次数。这里采用至少一次消费及幂等发布，没有跨 Kafka、SQLite 和文件系统的单一分布式事务。

### 同机 Kafka 实测

对照版本为 `a46632b7eda3`。使用[原有基准脚本](../tools/bench_broker.py)和单机 Kafka 3.9.1、KRaft、Java 21、confluent-kafka 2.16.2。代理、控制器和广播地址限于 127.0.0.1，TLS 1.3 双向认证。每轮另建主题和消费组，一次发送 10,000 条不同的合成 JSON，共 1,195,024 字节，两个分区、16 台模拟主机、64 个主体组合，接收后一次发布并检索。两个版本在同一主机上交替运行。最终五轮每版的中位数如下，括号内为最小值与最大值。速率单位为条/秒。

| 计时范围 | V5 | V6 |
|---|---:|---:|
| 打开队列至关闭消费者，含偏移提交 | 2,417.04（2,197.08–2,450.09） | 13,806.16（11,340.27–16,741.61） |
| 接收至首次检索完成 | 1,918.38（1,796.63–2,033.23） | 5,486.07（3,832.63–6,929.45） |
| 开始生产至首次检索完成 | 1,882.53（1,736.45–2,002.03） | 4,979.22（3,601.18–5,824.96） |

早一轮开发期对照每版也跑了五次，尚未加入状态读取的一致性事务，三项中位数分别为 1,455.04 → 8,749.23、1,245.94 → 3,922.59 和 1,230.98 → 3,710.29。两组共 20 次均验证 10,000 个独立事件编号、9,936 个候选关系、分区下一偏移 [5000, 5000] 和待发布量 0。最终组单次发布用时中位数为 1.013 秒与 0.962 秒。环境存在并行负载，短测未隔离磁盘缓存或进程调度。基准未覆盖 `run` 多轮消费组重连、持续积压或多次增量发布，不支持每秒 50,000 条持续处理的结论。

仅在一次性测试代理上按[原有方法](V5OPS.md#kafka-端到端测量)分别运行两个版本。`TEST_PORT` 指临时代理端口，证书目录包含 `ca.pem`、`client.pem` 和 `client.key`，服务端证书应覆盖回环 IP。

```bash
python tools/bench_broker.py --port "$TEST_PORT" --certs /private/test-client --disposable
```

## 5.6　Rust 分片与查询执行计划

沿用[有序分段格式](SCALE.md)，只支持该格式约定的紧凑序号、主体候选与版本前驱。每行有两个 32 位槽。支持 AVX2 的 x86-64 主机在建索引和页校验时用向量指令统计有效槽，其他情况用标量路径。两种路径有一致性测试。无单独 SIMD 提速结论。

```bash
cargo test --release --locked --manifest-path native/segments/Cargo.toml
cargo build --release --locked --manifest-path native/segments/Cargo.toml --bins
S=native/segments/target/release/tg-segments
python tools/stream_cluster_check.py "$S"
```

脚本在临时目录中生成并逐条校验 1,048,576 条合成记录，使用 OpenSSL 3 生成临时证书，启动四个独立 Rust 子进程及本机四个回环 TLS 端点。每个节点只持有清单和自己负责的数字索引。以 1,048,575 为种子做 32 跳回溯，候选模式实测 65 个序号、16 页、47 次请求，其中一次取自冷卷。相同查询再次运行有 63 次页命中和 0 次未命中。严格与候选两种结果均和本地 `trace`、`plan` 一致。脚本还验证错证书、错清单、错分片、损坏热页均拒绝，修复后重启恢复。没有跨物理主机、1 TB、生产高并发或自动扩缩容实测。

### 使用自己的授权分段

1. 在可信机器上用 `tg-segments verify ROOT` 完成全量重放。通过独立可信渠道固定生成阶段给出的清单 SHA-256 为 `PIN`。本机执行 `tg-segments plan ROOT PIN 9001 6 32` 可查看真实执行过的层宽、访问页、命中与未命中、结果序号。末尾加 `strict` 排除主体候选。缓存参数为 1 至 256 页，每页索引最大 64 KiB。
2. 选 1、2、4、8 或 16 个节点，按清单中每页的 `start` 确定分片 `(start // 8192) % 16`，再对节点数取余得到从零开始的所有者。追加可能产生未填满的页，不能直接按事件序号求归属。把同一 `manifest.json` 和各自的 `shard-NNNN/START.idx` 复制到独立只读卷，保留目录结构。工作节点不需要原始事件、压缩段或检查点。`--cold` 可指定另一只读卷，仅当热卷完全缺页时使用。损坏或摘要不符会报错。冷页进入本机 LRU。缓存固定于同一摘要，更新数据需要重新部署并固定新清单。
3. 使用专用受控网络、独立 CA、包含 IP SAN 的服务端证书及单独的协调端客户端证书。固定的端点指纹均为证书 DER 编码的 SHA-256，可用 `tracegraph.team_network.fingerprint` 计算。每个工作节点只准一个协调端指纹，不能把它共用于其他案件。部署者负责保护清单、索引和密钥。仅允许具体回环或 RFC 1918 IPv4 地址。TLS 连接仍要求双方的 CA 校验和指纹匹配。
4. 下面示例为单节点。多节点时每个工作端分别指定 `--owner`、`--count`、`--bind`，查询端按所有者顺序重复 `--node IP PORT PIN`。在各自的终端运行。

```bash
python -m tracegraph.stream_cluster --ca ca.pem --cert server.pem --key server.key --pin "$PIN" \
  worker /private/hot --binary "$S" --owner 0 --count 1 --client-pin "$CLIENT_PIN" \
  --bind 127.0.0.1 --port 9444 --capacity 32 --cold /private/cold

python -m tracegraph.stream_cluster --ca ca.pem --cert reader.pem --key reader.key --pin "$PIN" \
  trace /private/hot/manifest.json 9001 6 --node 127.0.0.1 9444 "$SERVER_PIN" --strict
```

协调端按层和分片分组，最多并行访问节点数个端点。每个节点串行处理，每次仅接受固定清单、严格开关和至多 128 个递增序号。不传路径、案件内容或任意 SQL。每个查询限 64 跳、4,096 个节点、256 页、512 次调用。单次套接字操作超时 5 秒，调度和等待结果有 30 秒预算，结束时仍可能等待线程退出。节点异常时不返回部分结果。协调端信任已登记节点正确返回其负责的前驱。不能抵抗已控制的工作节点。需要独立核查时在可信机器上重放原始分段。

## 协调数据库主备演练

在 Linux 非 root 用户下准备 PostgreSQL 16 服务器工具和 `requirements-enterprise.txt` 中固定的 psycopg。只在一次性测试环境运行，无需已有数据库服务。

```bash
python tools/stream_replica.py --disposable --pg-bin /usr/lib/postgresql/16/bin
```

[演练程序](../tools/stream_replica.py)不接受外部 DSN 或已有数据目录。两套实例只监听各自临时的 127.0.0.1 端口。私有临时目录内生成随机 SCRAM 凭据和密码文件。程序仅输出测试阶段或汇总。使用 `pg_basebackup` 建立物理副本，运行 `pg_verifybackup`，确认同步流复制进入 `remote_apply`。随后通过实际 `tracegraph.cluster.Cluster` 迁移表、签发一次性挑战、写入回执并申请租约。确认备库已重放，关闭主库，验证同一多主机 DSN 拒绝未提升的只读端点，再显式执行 `pg_ctl promote`。提升后同一 DSN 自动选择可写实例。

本机 PostgreSQL 16.2、psycopg 3.3.11 实测通过。提升前后两条回执顺序保留，挑战只能消费一次，未过期租约不能被接管，过期后新工作进程取得第 2 代租约。旧进程、旧编号和重复完成均被拒绝。测试结束后停止实例并清理临时目录。

应用在私有 `postgres.dsn` 中配置多地址及对应端口，继续由 `Cluster.connect` 选择 `read-write`。生产网络需另行部署 TLS 验证和合适的访问控制。此演练只覆盖协调表和有序停机后的人工提升。它不复制证据卷、不提供自动选主，也不保证进程崩溃时零数据丢失。生产切换必须隔离旧主，核对复制位置并重建备用节点。

## Kubernetes 双工作节点验证

仅在本仓库的 Linux GitHub 托管临时运行器执行 [verify_kind.py](../tools/verify_kind.py)。部署工作流构建本地镜像后运行 `python tools/verify_kind.py --disposable --github-hosted`。脚本使用新的 HOME、独立 kubeconfig 和随机集群名，创建一个控制平面及两个工作节点。只对临时合成案件目录执行受限的属主变更，退出时删除集群并恢复目录属主。密钥、口令和集群配置不输出到日志。

验证部署启用两个副本和 `allowSharedPosixLocks=true`。确认两个副本位于不同节点后，通过仅绑定回环的端口转发和双向 TLS 分别查询五条合成记录。封锁一个节点的调度并删除该节点上的网关 Pod，验证存活副本和 SDK 备用路径。恢复调度后，重新查询替代副本。该验证须以实际工作流结果为准。

多副本部署要求主机级反亲和性，工作节点数量至少等于副本数。滚动更新和 PodDisruptionBudget 均允许一个副本不可用。可选 `namespaceOnlyIngress=true` 限制命名空间内 Pod 通过 TCP 8443 访问网关，需要支持网络策略的 CNI。端口转发不验证 CNI 的策略执行。测试用的是同一宿主机目录经 kind 挂载到两个节点的专用卷。它不能证明跨主机存储支持 POSIX 锁、物理节点故障切换或生产集群可用性。
