# 4.0 运行与交接

桌面程序默认不联网、不主动发现设备。以下工具适用于受控环境中的源码部署，使用独立 Python 3.12 虚拟环境，在仓库根目录执行。普通桌面安装无需这些命令。用 `python3 -m pip install -r requirements.txt -r requirements-ops.txt` 安装可选组件。下文所有路径均为示意，保留卷上的真实内容与密钥不得入库。

## 快速解锁

4.0 沿用成员口令、Argon2id 参数、密钥封装、策略认证和归档 SHA-256 校验。拥有当前搜索投影的案件在解锁或锁定时无需解包。登录事件单独加密，连同快照和最多 2,048 条待合并记录写入同一个已认证的策略事务。操作成功提交后才创建进程内会话。需要展开归档时在临时副本中按原时间还原记录，下次完整写入时合并，避免重复。旧版无索引案件和日志容量用满时仍会走完整路径。取证、导出和图分析可能展开临时明文。关闭旧客户端、备份整个目录再升级，避免用旧版打开含待合并日志的副本。

沿用[上版基准](V3.md)，同一份 333,939 条 OpTC 数据。明文 654,463,357 字节，保护后 858,917,601 字节。保护 39.055 秒，之后单独解锁一次 0.881 秒，3.0 同项 9.293 秒。解锁后第一次取一条 15.54 毫秒。后续 50 次完整编号 P95 7.92 毫秒，重复片段 P95 165.04 毫秒，不同编号末八字符 P95 148.15 毫秒。单次解锁测量受缓存、硬件影响。保护耗时仍较长，短词和高频词可能需要全表扫描。

## 持久流窗口与解析器

在已加密的私有卷创建工作目录。下面只导入五行合成记录。POSIX 下队列目录必须仅当前用户可读写。每个队列绑定唯一主题、案件、时间容忍度和解析设置。

```sh
mkdir -p /private/tg/cases
python3 -m tracegraph.stream enqueue --spool /private/tg/q --case Stream --topic lab --kind replay < fixtures/01_backward/events.jsonl
python3 -m tracegraph.stream status --spool /private/tg/q --case Stream --topic lab --kind replay
python3 -m tracegraph.stream publish --spool /private/tg/q --case Stream --topic lab --kind replay --root /private/tg/cases --drain
```

- `enqueue` 从标准输入读取最多 5,000 行，每行不超过 1 MiB。用 `--start-offset` 指定批次起点。相同分区和偏移的相同内容可安全重放，冲突整批回滚。队列容量默认 20,000 条或 128 MiB 待处理内容。存在背压时先发布。积压为本地待发布条数及字节，没有替代代理端监控。
- 每个分区的最高事件时间减去容忍度，取各已见分区的最小值作为水位。到达时已超出本分区容忍度的记录标迟到。未加 `--drain` 只发布水位之前及等于水位的记录。每个受影响的主体按时间重建相邻候选，重叠时段断开。仅作为预览，正式发布仍通过全量案件规则构图。发布失败保留队列，每次成功清空已发布行的消息体，保留去重摘要和候选关系。队列没有自动过期策略，持续运行需监控磁盘。SQLite 删除不保证介质抹除。
- Kafka 或 Redpanda 使用 `receive`，其他参数同上，另加 `--broker-config /private/broker.json --seconds 60`。JSON 必须提供 `bootstrap.servers`、`group.id`、`ssl.ca.location`，可以指定 `ssl.certificate.location` 与 `ssl.key.location`。只允许 TLS 和服务器身份验证。客户端手动订阅，先提交本地事务，再提交各分区偏移，异常时重新启动。一次运行有时限，长任务可由调度服务循环执行。按至少一次投递设计。需要本机私有卷，命令行发布示例为普通案件。不要把队列或发布路径指向源码、同步目录或不可信位置。
- 解析器 SDK 只解释[声明式字段映射](CLOUD.md)，可调用 `tracegraph.stream.preview(spec,rows)` 或 `python3 -m tracegraph.stream preview --plugin /private/map.json < /private/sample.jsonl` 验证样本。生产入队时选 `--kind plugin --plugin /private/map.json`。不加载第三方可执行代码。

## 组织、访问和审批

[协作手册](NETWORK.md)的 TLS 配置仍适用。策略 1 保留原行为。策略 2 将案件置于 `<root>/tenants/<tenant>/.protected`，在服务器上预先创建各租户的私有目录和成员，使用对应目录为案件根。下面的证书指纹和到期时间仅作格式示意，需换成实际登记值。

```json
{"version":2,"members":[{"sha256":"0000000000000000000000000000000000000000000000000000000000000000","tenant":"research","case_id":"Lab","user":"Reviewer","until":1800000000,"methods":["search","notes","tasks","decision"]}]}
```

- 服务按已验证的客户端证书定位租户、案件和成员，逐次校验策略、有效期、操作白名单和本地角色。策略变更后旧连接退出。租户只能用小写 ASCII 代号。同一协调机上由管理员负责操作系统隔离与目录权限，无法防御已控制服务器的人员。
- 联合身份可在单条策略中加 `"sso":{"issuer":"https://id.example.invalid","audience":"TraceGraph","subject":"Reviewer","key":"/private/idp.pem"}`。`connect --sso` 在本地隐藏输入已由组织身份系统签发的短期 RS256 断言，核对预置公钥、签发方、受众、主体、时间、`amr` 中的 `mfa` 与 `cnf.x5t#S256` 对应的客户端证书。令牌有效期上限一小时。外部身份提供方负责登录与签发，程序没有内置浏览器登录页。仍需案件口令解封成员密钥。
- 在受控登记机执行 `python3 -m tracegraph.federation enroll --public /private/reviewer.bin`，通过独立渠道复核公钥指纹。入库后在该成员的策略里增加 `"credential":"/private/reviewer.bin"`，客户端选 `--fido`。使用本机第一个 HID 安全密钥，要求用户验证。每次建立会话都生成新挑战。`endorse` 与 `verify` 使用相同的 `--public`，另加 `--document /private/proof.json --assertion /private/approval.json`，前者生成绑定特定文件的硬件确认，后者复核。确认只能说明该凭据批准了这些字节，不能说明批准时间或持有人法律身份。
- [审批工作台](V4DESK.md)支持 `gate`、`request`、`tasks`、`decision`。默认关闭。管理员开启后，报告导出与签名分别要求另一个管理员批准。绑定双方账户密钥、当前快照、用途与查询，24 小时有效。成功后标记已使用。批准范围是查询，涵盖其不同导出格式。审批不限制操作系统层复制、备份或已经分发的材料。导出目录与策略库不在同一事务中，意外中断后应核对两侧记录。

## 冷备与完整性检查

备份在写锁内复制现行密文和 SQLite 策略，按内容摘要追加到挂载卷。不同卷应位于独立故障域。保管人单独保存返回的 `receipt`，不能只信任备份目录内的清单。可使用管理员管理的对象锁定或只写一次存储，普通文件系统上的程序约束不能替代介质级写保护。

```sh
python3 -m tracegraph.resilience backup --root /private/cases --case Lab --volume /mnt/replica-a --volume /mnt/replica-b --interval 3600 --repeat 24
python3 -m tracegraph.resilience drill --root /private/recovery --case Lab --volume /mnt/replica-a --volume /mnt/replica-b --receipt "$RECEIPT" --admin Lead
```

`drill` 在私有临时目录验证文件、成员策略、归档、各快照、原件摘要及审计。首个卷缺失或文件损坏时读取同一摘要的其他副本。先停止旧节点写入并核对恢复点，再将 `drill` 改为 `promote`，只允许发布到不存在的目录。服务切换、证书和路由由运维人员控制。没有多主写入、自动选主或零数据丢失保证。备份会保留旧密钥封装与成员名单，恢复前务必核对已撤销成员。

## 时间戳、诊断与交付

- `python3 tools/release_guard.py timestamp-request /private/proof.json /private/stamp.tsq` 在本机创建 RFC 3161 请求。由组织渠道取得响应后用 `python3 tools/release_guard.py timestamp-verify /private/proof.json /private/stamp.tsr --ca /private/trusted.pem` 检查。需要 OpenSSL。测试使用临时本地证书，没有接入正式时间戳机构。
- 源码 IPC 可加 `--metrics-dir /private/metrics` 启用本机 OpenTelemetry 计数和时延直方图。目录应预先存在。按操作和成功状态聚合，正常结束时写 JSON，不记录案名、输入参数或原文。默认无网络导出。
- `python3 tools/release_guard.py sbom` 输出 CycloneDX 1.5 清单，范围是 Python 直接固定依赖及 npm、Cargo 锁文件，不含系统 WebView、所有 Python 传递依赖或硬件驱动。`python3 tools/build_cli.py` 固定排序、时间与换行，生成可逐字节核对的 CLI。桌面安装包仍由各平台工具打包，未承诺逐字节一致。
- 在独立发布机用 `python3 tools/release_guard.py sign --keys /private/release --installer /private/feed/TraceGraph_4.0.1_amd64.deb --release 4.0.1 --expires 1800000000` 生成限时清单。示例版本不代表现有发布，时间为 Unix 秒。通过独立受信任渠道预置公钥。每个系统架构用独立目录。源码命令 `stage --feed ... --target ... --public ...` 或启动引擎前显式设置 `TRACEGRAPH_UPDATE_FEED`、`TRACEGRAPH_UPDATE_STAGING` 两个绝对目录以及 `TRACEGRAPH_UPDATE_PUBLIC` 公钥，即可在启动时检查本地或挂载目录并自动暂存更新。校验签名、文件名、版本必须高于当前程序、时限、大小及 SHA-256。安装需手动执行。此机制没有取代 Windows 代码签名或 Apple 公证。当前没有分发生产更新密钥。
- `python3 tools/verify_operations.py` 在 Linux 的临时目录内执行软件凭据、双租户、策略变更、指标脱敏、签名、时间戳请求和构建一致性测试。需要 OpenSSL 3 与上述可选依赖。未连接真实代理、外部身份提供方或硬件密钥。

## 大图工具

```sh
rustc --edition 2021 -O native/topology.rs -o /private/tg-topology
/private/tg-topology generate /private/sample.csr 100000000
/private/tg-topology inspect /private/sample.csr
/private/tg-topology bench /private/sample.csr 4096 4
/private/tg-topology walk /private/sample.csr 12 6 0
```

生成固定度数的有向无环合成拓扑，尾部降度，开头补足总边数。`inspect` 检查偏移单调性、长度、结束字节总数，在支持 AVX2 的机器上向量化计数。该检查不代替文件摘要与逐条边界校验。`walk` 参数为节点序号、跳数和严格标记，仅返回有界节点序号、边数和截断状态。可直接读取[快照压缩索引](ADJACENCY.md)的前向或后向文件。`tools/graph_index.py walk --mapped` 可使用只读内存映射，按系统缓存调度冷热页。文件必须来自私有、不可并发改写的受信任快照。正式证据结论回到原始快照验证。

本轮真实生成 100,000,000 个序号和 500,000,000 条合成边，单向文件 900,000,032 字节。四线程对 4,096 个分散起点做六跳预览，热缓存 P50 为 26 微秒、P95 为 81 微秒。合成数据只含拓扑，不能推断亿级原始事件的导入速度、全案溯源时延或 50,000 事件每秒的持续处理能力。另用 OpTC 333,939 节点、39,511 边，前向和后向各抽 128 个起点，Rust 与 Python 节点集合、边数和截断标记一致。

## 独立时间基线

先将测试期 eCAR 导入单独的案件。只用更早且来自另一组主机的 eCAR 压缩文件统计动作、对象和主体活动间隔。临时目录必须位于私有卷，排序期间含明文。

```sh
python3 tools/context_baseline.py --prior /private/24.json.gz --root /private/cases --case HoldV4 --scratch /private/temp --trim-prior
```

默认遇到时段重叠就拒绝计算。显式选择 `--trim-prior` 会在拟合前丢弃所有不早于测试集首条记录的参考行，并报告数量。保留部分仍须与测试集主机互斥。参考文件 899,926 条中剔除 32,202 条，余下 867,724 条中可学习 785,096 条。测试集 333,939 条中可计算 319,440 条，另外 14,499 条保留未知。覆盖率 95.66%，两组可评分上下文的 Jensen–Shannon 散度为 0.048591 比特。该实验度量稀有程度，无真实正负标签，不能据此估计检出率或误报率。

### 流式输入实测

用 `python3 tools/bench_stream.py --scratch /private/temp` 运行五轮独立测试，每轮生成一万条合成回放，分四个分区、每批 2,500 条，本机持久化后一次发布。测试还核对快照事件数，并重开队列重复提交首批，验证没有新增记录。Linux 本机入队速率中位数 16,867 条/秒，含快照的中位数 7,060 条/秒。计时不含合成数据生成、网络代理或验证，不能代表持续负载。

加 `--spacing 1000 --runs 1` 使记录相隔一千秒，原始批次触及 1,044 个日期与主机桶组合，最初超出单次写入默认上限。现按至多 128 个不同分区拆分写入，复测整批发布成功。另用 1,025 个日期进行独立回归，通过 DuckDB 对账。
