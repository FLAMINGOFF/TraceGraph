# V7 物化视图、持续吞吐和网关切换

## 固定快照的增量视图

[view7.py](../tools/view7.py) 为已授权的普通案件单独创建本机分析缓存。源索引始终以只读模式打开。受保护案件拒绝导出。缓存保留时间区间、动作、关系和事件编号摘要，仍然敏感。将缓存目录放在版本库与案件根目录之外，限制为当前用户访问，并随案件保留政策一起管理。使用可信存储单独保管程序返回的完整 `pin`，无需额外部署服务。

```bash
python tools/view7.py build "$CACHE" --root "$CASES" --case Lab --width 1000000
# 保存输出中的 pin 到 OLD。追加证据、生成新快照后再次构建
python tools/view7.py build "$CACHE" --root "$CASES" --case Lab --width 1000000 --parent "$OLD"
# 将新 pin 保存到 NEW。下例时间适用于 fixtures/01_backward 的事件
python tools/view7.py summary "$CACHE" --pin "$NEW" --verify
python tools/view7.py tier "$CACHE" --pin "$NEW" --cutoff 12000000
python tools/view7.py frontier "$CACHE" --pin "$NEW" --start 9000000 --end 15000000 --seed 0 --hops 5
```

- `--sid` 可以固定非 HEAD 的快照。增量构建要保留父快照。当前与上一版索引必须具有相同案件、根目录、解析器和规则版本。比较双向增减的事件时间、区间、动作与出边。迟到事件导致旧出边消失时，旧源端所属桶也重建。未变的桶校验后复用。原始数据库比较及摘要复核仍需扫描数据，增量节省的是视图生成和存储成本。
- 所有时间单位均为 UTC 微秒。视图以时间中心按桶统计，`summary` 的可选起止时刻必须对齐桶边界，统计按源端计入的出边，目标可以落在窗口外。默认仅读取与独立 pin 一致的清单，需要验证所有选中块可用时加 `--verify`。每个视图最多 65,536 桶，每桶原始 JSON 上限 32 MiB，内存估算超限时更早拒绝。可缩窄桶宽或按时段拆分源案件。
- `tier` 把截止时刻之前的整桶转成压缩冷块，其余保持热块。调整截止时刻可将冷块恢复到热层。两层在同一 SQLite 库内，事务失败时回滚，共享块只改一次。旧 pin 仍指向相同的逻辑内容。报告中的存储量仅合计当前视图引用块的载荷，其他快照、日志、空闲页与索引另外占用空间。
- `frontier` 仅纳入整个不确定区间落在左闭右开窗口内的事件，按 `t,id` 升序从 0 编号。仅保留两端均入选的关系。默认排除同进程候选关系，`--include-candidates` 才加入，`--backward` 可逆向遍历。解压前的预算按块原始长度累计，最多 160 MiB，运行时对象会占用更多内存。可用 `--backend metal` 或 `--backend cuda` 接入[现有 GPU 前沿计算](../tools/gpu/README.md)，逐个节点对照 CPU 最短跳数。遇到不一致会中止。图距离仅供结构分析，不能推断因果或人员责任。

本机以 [sustain7.py](../tools/sustain7.py) 的 `message(i)` 生成 20,000 条合成事件，随后追加 5,000 条，桶宽 1,000 秒。25 桶中复用 19 桶、重建 6 桶，前 20 桶降为冷层后载荷由 5,676,881 降至 2,256,899 字节。全窗严格图保留 6,256 条版本边，排除 24,936 条候选边。CPU 试验通过，本机未验证 CUDA 或 Metal 设备。随机增量对照、旧 pin 复读、损坏块与迟到冲突测试见 [test_scale7.py](../tests/test_scale7.py)。

## Kafka

采用单事务序号分配、批量插入、同批重放去重及首批主体尾部快速构建。事务提交后才同步确认分区偏移。仍使用完整快照发布和原有证据核查。沿用 [V6 消息与代理配置](V6STREAM.md)，仅在独占临时、单节点、双向 TLS 的本机 Kafka 上运行。工具会新建随机主题及消费组。测试后由实验环境统一回收。

```bash
python tools/bench_broker.py --port "$PORT" --certs "$CERTS" --disposable
python tools/sustain7.py --port "$PORT" --certs "$CERTS" --disposable --seconds 30 --rate 2000
# 仅在有足够磁盘和 CPU 的专用测试机运行长测
python tools/sustain7.py --port "$PORT" --certs "$CERTS" --disposable --seconds 1800 --rate 55000 --goal 50000 --batch 50000 --drain 300
```

同机 Kafka 3.9.1、confluent-kafka 2.16.2、TLS 1.3，两版各预热一次，再交错运行五次，每轮一万条。每轮均校验两分区偏移、完整 ID 集、候选边与无积压。下表为同一轮环境的中位数，负载未隔离。

| 每秒条数 | 6.0 的 28a0170 | 本轮 |
|---|---:|---:|
| 打开队列到关闭消费者，含偏移确认 | 9,936.00 | 13,961.76 |
| 开始生产至首次检索 | 4,344.46 | 4,736.99 |

持续试验由独立线程按预定速率发送。单个主题与消费组连续运行，每个窗口更换临时合成案件，完整发布、首次检索并复核每个载荷摘要、索引 ID 和偏移后回收本轮临时数据。轮换案件不会保留跨窗图关系。统计以首次检索完成时间归入对应分钟。只有时长至少 1,800 秒、所有分钟都达标、指定条数全部确认和核验，`target_passed` 才为真。临时磁盘预检不涵盖异盘代理，运行前还须检查代理数据卷余量。慢消费者可在 `--drain` 指定的额外时间内继续处理，当前发布与校验可能超时后才结束。若生产者在截止时间之后才完成，截止时积压量显示为空。

30 秒试验按 2,000 条/秒调度。截止时可检索 50,000 条，31.04 秒完成全部 60,000 条核验，两个分区的下一偏移各为 30,000。另以 `--seconds 2 --rate 50000 --drain 120` 短暂施压。计划发送十万条，生产者 3.47 秒才完成确认，两秒内尚无已发布窗口，18.43 秒核完十万条。持续五万条/秒未达标。本机空间不满足长测或 [1 TB 完整导入](../tools/verify_capacity.py) 要求。

## 双网关只读演练

```bash
python tools/rehearse7.py
python tools/rehearse7.py --lab --primary "$PRIMARY" --secondary "$SECONDARY" --certs "$CLIENT" --port 8443 --rounds 30
```

第一条命令只在回环地址临时启动两个 mTLS 网关。本机实测两端初始查询、停主后 SDK 转到备用、恢复后读主，共四次一致。第二条仅适用于已配置且获准测试的专用实验网关。两端预置租户 lab、案件 Fixture、相同只读测试成员与 `fixtures/01_backward/events.jsonl`，策略只分配 search。使用专用临时证书目录中的 ca.pem、reader.pem、reader.key 和交互输入的临时口令。工具不执行远端停机，演练时由部署方控制主端维护窗口。每隔两秒执行一次完整检索并对照首次结果。没有发生切换时 `observed_switch` 为假，不能据此宣告容灾通过。实际跨机器切换、证据卷复制、数据库自动选主均待独立验证。
