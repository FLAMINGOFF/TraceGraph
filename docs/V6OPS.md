# 保全、交接和网关

桌面安装包不会启动网关或自动投递工单。服务、取证与研究命令需从源码目录执行。私有输入、密钥、凭据、账本和测试输出全部放在仓库之外。

## 保全日志

```bash
umask 077
python3 -m tracegraph.privacy keygen --kind owner --key "$PRIVATE/keeper.key"
python3 -m tracegraph.retention "$ROOT" Lab status
python3 -m tracegraph.retention "$ROOT" Lab hold --previous "$HEAD_HASH" --key "$PRIVATE/keeper.key"
python3 -m tracegraph.retention "$ROOT" Lab status --owner "$PUBLIC" --previous "$PIN"
```

首次使用时确认案件和根目录，空日志头是 64 个零。保管员通过独立渠道保存首次公钥和每次返回的新日志头。`status` 逐项核对签名、顺序、前项摘要与指定的外部锚点。首次签名固定后续签名人。签发保全后，应用删除路径会在同一写锁内拒绝删除。`release` 需要最新可信头和同一签名密钥，解除动作不会销毁数据。可用 `--until` 指定不可提前缩短的 Unix 秒下限。即使到期仍需显式解除保全。

本地 SQLite 日志位于根目录 `.retention`，与案件分开备份。它不能抵御文件系统管理员移除整个日志、替换整套工作区或回拨系统时间。签发保全前应使用[加密检查点](OPERATIONS.md)复制原件，并另行保护副本、密钥及保全记录。保护转换会退役原明文工作副本，保全不冻结标注操作。保护案件沿用原有删除限制。

可选 `tracegraph.retention.lock_receipt(client, bucket, head, expiry)` 只接受操作者预先配置的对象存储客户端。只写 32 字节日志头，要求不覆盖已有键，按返回版本复查 COMPLIANCE、到期时间、长度及 SHA-256 校验和。`expiry` 用 UTC 整秒。失败时先核对远端版本。此功能只有模拟客户端验收，没有上传证据，也没有验证生产 WORM 设备、企业密钥库或法律合规性。字段级权限及计数预算见[隐私工具](PRIVACY.md)。

## 告警交接

新告警第一次由具备写权限的用户打开时记录起算时间。置信分至少 80 的默认期限为 15 分钟，其余为 4 小时。时间来自本机。MTTA 从首次发现到分派，MTTR 到关闭，缺历史时间的旧记录不参与均值。分组按共享事件的连通性计算。每个告警最多展示 64 条事件，截断会提示，分组不继承审批。

```bash
python3 -m tracegraph.soc test-rule "$PRIVATE/versions" "$PRIVATE/rule.yaml" "$PRIVATE/samples.json"
```

样本为 JSON 数组。每行有布尔 `expected` 和 `row`，后者需含 `id,host,actor,op,pid,kind,object,origin_id` 及可选 `meta` 对象。上限一万条。按 YAML 原文摘要保存独立版本，输出 TP、FP、TN、FN。失败样本也保留供回归，不自动启用新规则。

[Jira 与 ServiceNow](../tracegraph/soc.py) 默认只在本地生成预览。显式 `dispatch` 限加密案件，需要不同账号分派和审批，且审批人须为管理员。操作者另行授权后才运行，先核对 `--help` 中的案件、运行、告警、私有账本、用户以及与告警编号相同的 `--confirm`。若用了输入源，必须使用相同原文重建审批对象。`--config` 指向预先批准的 mTLS 接口，配置包含 `target,host,ca,cert,key`，Jira 另需 `project`。只提交固定标题、编号和目标所需的最小字段。厂商若要求其他认证，需要专门的内部接入网关。请求前在指定账本独占创建预留文件。超时需要人工对账，不自动重发。多个操作者须共用同一账本。本轮没有对外发单。

## 网关

按[部署指南](V5OPS.md)配置 mTLS、二版策略和可选 OIDC/SAML。使用浏览器客户端证书打开网关根路径。只展示当前证书授权的案件、检索、回溯、笔记或任务。联合身份启用时需要独立签发的断言。网关不签发外部身份、不改变权限，用户和租户配置仍通过部署配置管理。清空按钮丢弃旧请求的迟到结果。口令及断言不会写入浏览器存储。

`--tenant-rpm` 默认 120，按网关进程内相同租户的分钟窗口限制 POST，超限响应 429。重启重置，多副本不共享计数。已有 Python SDK 新增 `standby=(host,port)`，只在连接中断或超时后重试一次无断言的普通读请求。写操作、生成回溯、证书错误、授权失败和带挑战的请求不会自动重试。两个端点必须受同一信任配置保护。

- [TypeScript](../sdk/tracegraph.ts) 使用同源浏览器证书和 Fetch。`call('search',{limit:10},{password})` 返回结果，不保存登录状态。
- [Rust](../sdk/rust/src/lib.rs) 提供 `Client<T: Transport>` 和外部 curl 的 mTLS 实现。调用端指定受信任的绝对可执行路径、证书和目标。口令随标准输入传入，不进入命令行。测试用 `cargo test --locked --manifest-path sdk/rust/Cargo.toml`。
- `python3 tools/verify_console.py` 使用 Playwright Chromium。页面请求通过测试中继送到校验 CA 的本机 TLS 网关。覆盖查询、凭据清空、重置和小屏宽度。系统证书选择界面需在实际设备上验证。

服务恢复、分片查询及双节点工作负载演练见[流处理与主备](V6STREAM.md)。安装包签名和回退见[发布说明](V6RELEASE.md)。

## 容量验证

`tools/verify_capacity.py` 读取独立分区的 `*.jsonl`，每个分区遵守 [Rust 分段输入](SCALE.md)约束，从 E0 起、时间递增。跨分区不建立关系。默认仅检查空间和大小，不写输出。使用专用卷、已知来源和新的输出目录。执行模式逐分区计算原文摘要，拒绝重复分区，完整导入、逐条重建、核对关系、读取尾部并写入回执。仅全部通过才返回 `verified=true`。

```bash
python3 tools/verify_capacity.py "$INPUT" "$NEW_OUTPUT"
python3 tools/verify_capacity.py "$INPUT" "$NEW_OUTPUT" --execute
```

默认门限为 1,000,000,000,000 字节。另用 `--minimum 10000000 --execute` 完成四个合成分区的小规模试跑，共 29,029,280 字节、262,144 行、389,120 个父引用。默认预检返回未达标。该结果不代表 1 TB 或单个十亿级连续事件图。

## 一百名测试用户的排队延迟

运行 `python3 tools/verify_gateway_queue.py`，只在回环地址创建一个临时 mTLS 网关和一个五事件合成案件。创建 100 个临时只读成员，分别使用独立客户端证书，每人检索一次，不重试。客户端同时在途不超过 6 个请求。统计从全部入队开始，不包括生成身份和创建案件的时间。

本机一次测量中，100 人均得到正确的总量和两行结果，所有请求在 28.831 秒内完成。从实际发出到结果返回的 P95 是 4.356 秒，从排队到返回的 P95 是 28.143 秒。这项测试只验证受限并发下的访问，不代表 100 个同时在途的请求、大案件吞吐量或跨主机时延。
