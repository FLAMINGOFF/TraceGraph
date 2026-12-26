# 5.0 情报、告警和可选网关

桌面端默认离线。网关、订阅、备份工作进程和硬件辅助工具分别启动。只在受控网络和获授权的私有卷上操作。把证书、策略、秘密、原始导出和备份放在仓库之外。

## 从情报到工单预览

先运行一次溯源。在[情报与告警](V5DESK.md)选择格式、粘贴已获授权的 JSON，复核匹配事件及时间窗。

| 输入 | 支持的记录 |
|---|---|
| STIX 2.1 与 OpenCTI | Bundle、对象列表、GraphQL 的 `data.indicators.edges[].node`。仅支持文件名、SHA-256、IP、域名和 URL 的单项等式 |
| MISP | `Event.Attribute` 中的 filename、sha256、ip-src、ip-dst、domain、hostname、url |
| Splunk、Elastic、Wazuh、Sentinel | 分别接受带 host 与规则名的 results、含 host.name 的 hits、agent.name 与 rule.description、CompromisedEntity 与 AlertName |
| Sigma | 沿用受限本地规则解析器。空输入使用内置规则，互不信任的规则先人工复核 |

精确字符串匹配。时间上下界必须完整落入有效期，撤销和停用项不新建命中。按值标出有效性或置信度冲突，冲突项仍分别核查。外部源中的 ATT&CK 编号仅作标签。主机名相等不能证明两个记录有关联。每批最多 512 KiB，2,048 项、10,000 个观测和 256 个告警，每项保留前 64 个事件编号。

工作流依次分派、批准和关闭。保护案件中分派人与批准人必须不同。单机普通案件没有独立人身份保证。批准后可以生成只含复核编号的 Jira 或 ServiceNow 载荷预览，应用不提交外部工单。队列按快照、查询和指标关联，保管原输入才能重新匹配。重新导入变更后的指标不会自动关闭旧任务。

以下工具由操作者在本机显式运行。只读 TAXII 2.1 请求固定 HTTPS 集合，不读取案件、不跟随重定向，不通过环境代理。每次最多八页、每页请求 200 条，可用 `--ca`、`--cert` 和 `--key`。目录必须已存在。`rematch` 对普通案件保存的查询逐个复核，只输出汇总。保护案件在桌面解锁后操作。

```sh
python -m tracegraph.exchange taxii https://feed.example.invalid/collections/demo/objects/ /private/feed --polls 2 --interval 3600
python -m tracegraph.exchange stix /private/attributes.json /private/out.json
python -m tracegraph.exchange rematch /private/cases Demo-01 /private/out.json --source stix
python -m unittest discover -s tests -p test_v5_ops.py -v
```

## 受控服务

用 Python 3.12 和隔离的虚拟环境，或使用下方容器。实际启用前，在可信主机准备以下私有配置。

- 按[网络协作](NETWORK.md)建立 CA 和客户端证书。服务目录放 `ca.pem`、`server.pem`、`server.key` 和版本 2 的 `policy.json`。每条成员策略指定证书 SHA-256、tenant、case_id、user、until 和 methods。案件目录为 `/cases/tenants/<tenant>`，必须已有加密案件。每次请求重新检查策略，拒绝有交互式 FIDO2 要求的成员。口令仍必需。
- `providers.json` 必须显式提供。无附加身份代理时填 `{}`，仍遵守 policy 内置 SSO 要求。启用代理时该文件为证书指纹到规则的映射。未列入的指纹拒绝访问。不能同时设置同一成员的旧 sso 配置。修改代理配置后重启。外部身份认证由组织代理完成。
- 规则包含 `provider`（oidc 或 saml）、issuer、audience、subject 及指向本地公钥或证书的绝对路径 key。SAML 另需 recipient 和 mfa_context。客户端 POST 空对象到 `/v1/challenge`，由代理签发绑定随机数和证书指纹的断言，每次调用只用一次。OIDC 使用 RS256、MFA、cnf。SAML 仅接受由信任证书直接签名的单一 2.0 Assertion，经 Base64 传入。示例断言构造与约束见[隔离测试](../tools/verify_enterprise.py)和[校验实现](../tracegraph/organization.py)。
- 有代理或备份任务时必需 `postgres.dsn`，其余场景可不提供。使用专用数据库、启用证书与主机名校验，限制文件读取。可列出多个 PostgreSQL 地址，连接要求可写节点。启动时串行迁移表结构。数据库保存任务、随机数摘要和操作回执。防改触发器约束普通写入，数据库管理员仍能修改，重要摘要需另存并[离线锚定](../tools/anchors/README.md)。未实现数据库选主，需由外部服务提供。
- `/metrics`、`/health` 和 `/v1/openapi.json` 均要求已登记的双向 TLS 身份。网关每个实例最多同时处理八个连接。为监控单独签发证书，避免把案件口令交给采集器。参考 [Prometheus](../deploy/prometheus.yml) 和 [Grafana](../deploy/grafana.json)。只有显式设置 `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` 才向配置好的内部收集器导出调用名称与时间信息。

```sh
python -m pip install -r requirements.txt -r requirements-enterprise.txt
python -m tracegraph.gateway schema
python -m tracegraph.gateway serve --root /private/cases --config /private/config
```

### Python SDK

```python
from getpass import getpass
from pathlib import Path
from tracegraph.gateway import SDK

keys = Path("/private/client")
client = SDK("localhost", 8443, keys/"ca.pem", keys/"client.pem", keys/"client.key")
print(client.request("/health")["ok"])
# Example for a certificate and password policy without an additional broker.
print(client.call("search", getpass("Case password "), limit=10)["total"])
```

For a broker-enabled account, request a one-use nonce with `client.request("/v1/challenge", {})["nonce"]`. Ask the configured identity provider for a signed assertion and pass `nonce=nonce, assertion=assertion` to `call`. The client cannot select the tenant, case or account. Keep the private volume out of source control. Recheck the saved operation before retrying an interrupted write.

### 部署与恢复

```sh
docker compose config --quiet
docker compose build gateway
TG_CONFIG=/private/config TG_CASES=/private/cases docker compose up -d gateway

helm lint deploy/chart
helm template tracegraph deploy/chart
# Helm 3. Replace the image with a validated, privately hosted digest.
helm upgrade --install tracegraph deploy/chart --atomic --wait --timeout 5m --set-string image="$APPROVED_IMAGE"
```

容器以 UID 10001 运行。挂载前检查密钥和案件目录权限。Helm 需事先建立 Secret 和 PVC。配置在 init 阶段复制到内存，每次变更 Secret 后滚动更新。TCP 探针只检测端口，部署后另用客户端执行健康与小查询。单写卷升级时应先停旧实例或使用验证过的共享锁。Helm 的原子回滚仅涉及发布资源，不能回滚数据库和案件。桌面端继续使用[签名清单与暂存](OPERATIONS.md)，不会静默执行安装器。

Compose 的 ha 配置提供第二个本地端口 8444。多实例需要可靠的跨节点文件锁、原子重命名和共享卷，验证后方可将 chart 的 allowSharedPosixLocks 设置为 true。多节点负载切换、数据库复制和永久存储由部署方提供。切换前先隔离旧写入者。没有在生产集群做网络分区演练。

备份进程复用同一套配置与数据库。配置 `backup.json` 示例为 `{"volumes":["/replicas"],"schedule":[{"name":"daily","interval":86400,"tenant":"lab","case_id":"Review"}]}`。用 `docker compose --profile backup up -d backup` 或 `python -m tracegraph.gateway worker` 启动。各节点计划须一致，挂载同一组副本卷。任务由数据库分派，租约 600 秒，超时会重试。只有当前持有者能标记完成。长任务可能重复生成副本，需检查容量与回执。实际恢复必须使用独立保存的摘要和管理员口令，先演练，再恢复到新目录。见[增量备份](INCREMENTAL.md)和[字段投影](PRIVACY.md)。

`python tools/verify_enterprise.py` 只在临时目录测试本机证书与合成案件。若设置 TG_TEST_DSN 则还会在指定的空白测试数据库迁移并写入测试数据，切勿指向业务库。

## 真实代理和恢复演练的复现

以下两个脚本面向可丢弃的测试环境。先在隔离环境安装 `requirements.txt` 和 `requirements-enterprise.txt`。不要复用业务库、业务代理或生产凭据。

### Kafka 端到端测量

使用单机 Apache Kafka 3.9.1，KRaft，Java 21，双向 TLS 1.3。控制器、代理及广播地址均限制在 127.0.0.1。测试证书须包含该 IP，服务端强制客户端认证。客户端使用 confluent-kafka 2.16.2。专用目录放 `ca.pem`、`client.pem` 和 `client.key`。指定端口后运行以下命令。

```sh
python tools/bench_broker.py --port "$TEST_PORT" --certs /private/test-client --disposable
```

工具在测试代理创建一个随机命名的双分区主题和消费组，写入 10,000 条合成 replay 记录，轮流分配到两个分区。测试结束后应随隔离环境一起销毁主题和消费组。脚本会自动清理本机临时案件。计时不含代理启动、建主题、记录生成及最后逐页核对编号的时间。

| 本机单次运行 | 消费和同步提交位点 | 完成快照发布 | 从开始生产至首次检索成功 | 端到端吞吐 |
|---|---:|---:|---:|---:|
| 首轮测量 | 6.062 秒 | 1.705 秒 | 8.103 秒 | 1,234.08 条/秒 |
| 用仓库脚本复测 | 5.267 秒 | 1.243 秒 | 6.924 秒 | 1,444.28 条/秒 |

两次输入均为 1,195,024 字节，16 台模拟主机、64 个主机与主体组合。10,000 个编号全部可检索，候选关系 9,936 条。两分区下一位点均为 5,000，队列无积压。另用容量为 2 的队列接收 5 条记录，首次暂停后重启，最终两分区下一位点为 3 和 2。另一个消费组重放后没有重复发布。使用受限流式队列和普通案件发布路径。与[原生分段库](SCALE.md)的有序文件导入路径不同。未测持续生产压力、Redpanda 或多节点切换。

### 备用监听器和双副本恢复

为例行验证准备一个全新的 PostgreSQL 测试数据库。由本机受控配置注入 `TG_TEST_DSN`，不得放在仓库中。工具在该库创建表及测试回执，不会自动删除数据库。不要复用 `tools/verify_enterprise.py` 已经初始化的库。

```sh
python tools/verify_failover.py --disposable
```

本地 PostgreSQL 16.2 演练在临时私有目录创建合成保护案件。两个监听器共享卷，使用测试 CA 和即时生成的客户端证书。停掉第一台监听器后，测试客户端显式换用第二台，两次检索一致。再令一个模拟的旧租约失效，两个进程内工作线程竞争接管任务。完成回执只有一份，原持有者提交被拒。随后先执行只校验的恢复演练，再损坏第一卷的合成清单，验证可从第二卷恢复到新目录。演练结束后清理临时目录。该结果限于单机协调，不涉及跨机器的选主、DNS 切换或实际生产流量。
