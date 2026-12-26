# TraceGraph 实测记录

## 6.0.0 桌面测试版

[阶段范围](TASKS.md) · [三项调查功能](docs/V6DESK.md) · [基准表](docs/V6MODELS.md) · [吞吐与部署](docs/V6STREAM.md) · [本机推理](docs/V6CASE.md) · [保全与交接](docs/V6OPS.md)

### GitHub 独立验证

- [部署验证](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51894940871/job/160444791565)完成了双工作节点 Kubernetes 演练。在一台临时 Linux 主机上运行 kind 和两个实际网关 Pod，共享合成案件卷。初始两个端点各成功查询一次。停用一个 Pod 后，工作节点上的另一个 Pod 和 SDK 备用路径各成功一次。替补就绪后再次成功。共 5 次认证查询，集群随后删除。未验证物理机断电、跨区存储或网络策略的数据面。
- 同一次部署验证完成 PostgreSQL 16.16 同步物理复制、手动提升、旧租约拒写、备份恢复和四进程 TLS 分片一致性测试。macOS 运行了 Swift 类型检查，未使用真实硬件密钥。
- [公开样本验证](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51894940792)完成固定正例复测、模板基准和分组实验。另见[本地汇总数据](verification/v6-lab.json)，含分类计数、覆盖率、分组结论、两种本机模型模板用时与百账号排队测试。没有原始日志和用户输入。

### 七项优先复测

| 项目 | 实测与剩余条件 |
|---|---|
| 混合工作流 F1 ≥ 0.90 | 未达标。原 160 张图由 0.7883 到 0.7888，去边由 0.6028 到 0.7329。追加组 0.8000，全新 500 张为 0.7894 |
| 泛化回退 | 随机交换 0.7769 → 0.9664，新交换 0.7842 → 0.9687。新混合 0.7914 → 0.7894。新正常样本误报率 0.44%。保留原有对照，未把候选算法自动升为默认 |
| 持续 50,000 条/秒 | 未达标。最终五轮同机 mTLS Kafka 交错短测，每轮 10,000 条，生产至首次检索中位数由 1,882.53 到 4,979.22，消费含提交为 13,806.16。无积压，详见分段计时 |
| 真实标签和独立复核 | 公开 HDFS 7,940 块与 BGL 2,000 行。五次分组留出，计数加图平均 F1 为 0.6513 与 0.3955，纯图为 0.3269 与 0。未达到替换基线的准入条件。独立模板编号基线中位数 0.6842 与 0.9286，训练划分及输入不同。这些是系统日志异常，不能推导真实攻击 F1。100 对复核仍缺两份独立人工裁决 |
| 1 TB 全量 | 本机 Rust 存储复核 1 亿条完整合成事件。另一项分片查询测至 1,048,576 条合成记录，四进程结果与本地一致。容量程序以四分区 262,144 条通过全量导入及逐条复查。预检时可用约 4 GB，未跑 1 TB |
| 真模型 | 两份固定 GGUF 已用 CPU 和回环 HTTP 验证。聊天模板下 6/6 返回有效结构，只有 3/6 与本地分类一致，未改用有分歧的建议。另测 18 道不带答案的双语题，内置规则、R1 蒸馏版、SmolLM2 分别匹配 16、6、8 道。未验证全尺寸模型与 GPU |
| 高可用 | 临时 PostgreSQL 16.2 双实例同步物理复制、停主、手工提升、读写路由、过期租约拒写复测通过。两个 mTLS 网关在停止主监听后自动切换普通查询。未验证生产跨机容灾、自动选主和外部身份提供商 |

### 一亿条完整合成事件

用 6.0 发布模式的 Rust 分段程序按[既有命令](docs/SCALE.md)运行。1 亿条合成 JSON 的原始总长 10,221,224,014 字节，分 12,208 段，含 149,995,904 个父引用。生成、解析和写入共 194.43 秒，约每秒 514,331 条。所有分段文件合计 2,626,163,913 字节。独立解压、逐条重建和对照用时 211.99 秒，行数和父引用数相符。

100 个工作线程完成 2,000 次六跳索引查询，合计 646 毫秒，P95 为 19.60 毫秒。5.0 单次记录为 13.15 毫秒。本轮有并行任务，未隔离文件系统缓存。两次单点读数不能证明性能回退的原因。此项不计网络、用户认证、原文解析或渲染时间。与 Kafka 全链路计时和[百账号网关排队测试](docs/V6OPS.md)分别报告。

### 本地验收

- [Windows 首轮](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51894940776/job/160444791675)有 7 个回退用例在同一步报错。安装包临时副本改用可写且不截断的句柄执行同步，源安装包保持只读。原 10 项发布测试本地复测全部通过。
- 首轮 301 项中，旧调查助手的模拟响应在并行时顺序不稳。恢复旧接口顺序调用，仅联合复核并行。未改旧断言。补充跨页历史和分片边界测试后，最终本地回归 305 项全部通过，分支计入综合覆盖率 83%。冻结回放 14/14，身份测试 11/11。
- Rust 桌面测试 4 项通过，分段库 2 项通过。Rust 客户端测试和 TypeScript 严格类型检查通过。Linux 本机测试构建通过浏览器与打包引擎联测，以及 5.0 旧案件、九类来源、备份恢复与重放检查。网页控制台通过 Chromium 测试中继访问真实 mTLS，验证了检索、清空和手机宽度。
- 临时身份断言、FIDO2 软件凭据、双租户、三引擎并发写入 30 条笔记、撤权及备份副本损坏后的恢复均已验证。取证转换使用合成输入。没有对外发送工单、上传证据、代填人工复核或使用生产签名证书。

### 6.0 三平台验收记录

[构建代码](https://github.com/FLAMINGOFF/TraceGraph/commit/4cd03da1520143f695a08ed8b2bfeda3aae2ca3f) · [三端安装包](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51895680299) · [独立试装](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51896738679)

三个系统分别由干净的运行环境安装同一构建任务的产物，连续启动两次，核对保存的查询与 10 个事件、9 条关系的演示结果。下面的 SHA-256 对应解压后的单个文件。下载归档也已核对 GitHub 提供的摘要。测试包没有发布者签名或 Apple 公证。

| 平台及试装记录 | 安装文件 | SHA-256 |
|---|---|---|
| [Apple Silicon](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51896738679/job/160450556617) | TraceGraph_6.0.0_aarch64.dmg | `420895054ec64cf59c2e65a981691a20ad5d98a9a154f10794c42cf5ee3f996f` |
| [Windows x64](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51896738679/job/160450556750) | TraceGraph_6.0.0_x64-setup.exe | `a043d1080462631a7ad448d25be4eea3f5b2d4bc68383fec9367b7dbe763ca22` |
| [Linux x64](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51896738679/job/160450556858) | TraceGraph_6.0.0_amd64.deb | `461986f5571b6e6ba759aa9103eba17d65adaf2f9277c33d813864db1876a36c` |

- 修复后的各端均发现 305 项测试，未出现失败。Linux 主回归跳过 1 项可选依赖测试，覆盖率 83%，另装运维依赖后 9 项运维测试通过。macOS 跳过 4 项，Windows 跳过 5 项，涉及可选压缩图、身份依赖及操作系统文件权限。完整依赖下的本地 Linux 回归无跳过项。
- 使用从 GitHub 下载的 Linux 包提取引擎。分别用 [0.1](https://github.com/FLAMINGOFF/TraceGraph/commit/ee237503ac8e548dddede728853c6bb644bbad44)、[1.0](https://github.com/FLAMINGOFF/TraceGraph/commit/54f797291430b9967b7ecec0616f7cf85893ca18)、[2.0](https://github.com/FLAMINGOFF/TraceGraph/commit/929f45cd23a453ecbbb99cd161fe06624ce4e6d6)、[3.0](https://github.com/FLAMINGOFF/TraceGraph/commit/77ee2b0e30270fe31ef1dd9f195a01b981e1a282)、[4.0](https://github.com/FLAMINGOFF/TraceGraph/commit/4bcffa4ee5ae35ba40e0c6c78afcd6acd4153c75)、[5.0](https://github.com/FLAMINGOFF/TraceGraph/commit/a46632b7eda39aefa9f7a890e8298ce97eedfe79) 创建旧案，逐一通过原查询、时间修正、双快照、归档恢复与回放检查。九来源合成导入、三引擎协作及 Chromium 联调均通过。
- 安装包对应的应用代码为上述构建提交。后续变更仅涉及离线验证脚本、摘要和文档。工作流产物保留 14 天。同一 DMG 的[额外 macOS 15 兼容性检查](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51896942608)按固定构建编号、提交和摘要执行。

## 5.0.0 桌面测试版

[版本范围](TASKS.md) · [五个新视图](docs/V5DESK.md) · [评测设计](docs/V5MODELS.md) · [性能复现](docs/SCALE.md) · [可选服务](docs/V5OPS.md)

### 六项优先复测

| 问题 | 复测结论 |
|---|---|
| 复杂合成场景 | 在原 160 张混合图上 F1 从 0.2863 提升到 0.7883，按图重采样的 95% 区间 0.7596–0.8191。新增 500 张图为 0.7967，未稳定达到 0.80。固定合成集为 1.0000，去边为 0.8652。混合图去边为 0.6028，另一组随机交换图由 0.8087 降到 0.7769。保留旧模型供对照 |
| 正常突发误报 | 原 3,333 个正常事件中由 914 个减少至 20 个，误报率 0.60%。独立 500 张正常图为 0.50%。这些记录来自合成器 |
| 真实样本可评分比例 | 同一份 25 台主机的 333,939 条无标签 OpTC 切片，每页清空历史时在线 GraphSAGE 可评 144,460 条，按主机连续计算可评 332,905 条（99.69%），有 1,034 条弃权。桌面窗口不会自动读取其他分页历史 |
| 实际准确率与跨域验证 | 现可区分训练、反馈、准入及留出组并报告弃权、门限与置信区间。[公开正例复测](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51886433121)核对 313,018 条记录，在前 2,000 条里原 sage4 全部弃权，新增在线 GraphSAGE 可评 1,982 条，行为图可评 1,998 条。算法使用的上下文不同。无标签样本和公开纯正例均不能测量实际分类 F1。没有全量 OpTC、DARPA TC、LANL 和 CERT 的联合验证结果 |
| 独立人工复核 | 100 对均未收到两位评审的独立回复。提供状态、分歧、一致率与路径级指标计算，保留原始空卷，不代填 |
| 写入和全事件规模 | 标准输入导入 1,048,576 条有序合成事件，约 337,745 条/秒。另建 1 亿条完整合成事件，原始 10,221,224,014 字节，149,995,904 条关系。逐条复核通过。100 线程运行 2,000 次六跳热查询，P95 为 13.15 毫秒。独立拓扑实验为 10 亿节点、50 亿边。[两次真实 Kafka 本机短测](docs/V5OPS.md)各 10,000 条，从开始生产到可检索为每秒 1,234 和 1,444 条，未达 50,000 条/秒。未测持续负载、100 名联网用户、跨机分区和 1 TB |

### 服务与恢复验证

[部署工作流](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51886433201)通过。执行了 Rust 存储与遍历检查、软件验签、临时 PostgreSQL 与网关集成、Compose 配置验证、Helm lint 和模板渲染、Docker 镜像构建以及无网络只读容器的 OpenAPI 导出。macOS 上的 Metal 和 Secure Enclave 客户端通过 Swift 类型检查。没有在 Kubernetes 集群内运行，也没有实际 GPU 或安全芯片的运行结果。

本地另跑 [Kafka 入库复测与备用节点演练](docs/V5OPS.md)。切换到第二个监听器后得到同样的检索结果。两个备份工作线程争用失效的租约，只有一个提交成功。损坏第一份合成副本后，从第二份恢复成功。

### 本地核对

- Linux x86_64、Python 3.12，启用可选依赖和 NumPy。运行 `python -m coverage run --branch --source=tracegraph -m unittest discover -s tests -v`，255 项全部通过，语句与分支综合覆盖率 82%。
- `python tools/verify_replay.py` 的 14 组回放、`python -B tools/test_identity.py` 的 11 项身份检查、`tools/verify_network.py`、`tools/verify_collaboration.py` 和 `tools/verify_operations.py` 均通过。三个引擎并发写入 30 个笔记，撤权后审计记录共 31 个笔记。
- 使用独立的临时 PostgreSQL 16.2 运行 `tools/verify_enterprise.py`。两级迁移、一次性随机数、过期租约接管、拒绝旧持有者写入、回执保护、测试证书双向 TLS、OIDC 端到端调用、SAML 签名断言、指标和内存追踪均通过。没有连接生产 IdP 或托管数据库。
- `tools/verify_segments.py`、`tools/gpu/test_frontier.py` 和 `tools/anchors/test_anchor.py` 通过。后两项只验证 CPU 与软件向量。增量恢复在只更新策略的两代测试中复用 112,515 字节的归档，新增 20,480 字节策略库并完成受保护案件恢复演练。
- 前端编译、Tauri Rust 四项测试、打包引擎 IPC、Linux deb 和 Chromium 界面联调通过。用 4.0.0 源码创建合成旧案，再用 5.0.0 引擎核对两个快照、时间修正与归档回放。界面自动化以桥接方式替代系统文件选择。测试包未使用正式发布者证书或 Apple 公证。
- `tools/release_guard.py sbom` 列出 531 项直接 Python 依赖及 npm、Cargo 锁定组件的去重集合。清单不覆盖所有系统动态库。

### 5.0 三平台验收记录

[构建代码](https://github.com/FLAMINGOFF/TraceGraph/commit/c9b17ea086a73bcf49ffe23d9d0dccfd1b2f8808) · [三端安装包](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51886433193) · [独立试装](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51887926542)

三个系统分别在干净的运行环境安装同一构建任务的产物，连续启动两次，核对保存的查询与 10 个事件、9 条关系的演示结果。macOS 首次试装排队取消，单独重跑后通过。[macOS 15 兼容性任务](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51890758158)另行核验同一 DMG，结果单列。下面的 SHA-256 对应解压后的单个文件。下载归档也已核对 GitHub 提供的摘要。测试包没有发布者签名或 Apple 公证。

| 平台及试装记录 | 安装文件 | SHA-256 |
|---|---|---|
| [Apple Silicon](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51887926542/job/160427666325) | TraceGraph_5.0.0_aarch64.dmg | `07a37266f9ba892c9f7eb9e90a9fbdf15a0b4c28fd2e183d88fc2c1a159c6f74` |
| [Windows x64](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51887926542/job/160422328647) | TraceGraph_5.0.0_x64-setup.exe | `7e44af1615625ae29ec30dc9e85db4ff7c59ecebe825d26ef772ca4601d4ba64` |
| [Linux x64](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51887926542/job/160422328276) | TraceGraph_5.0.0_amd64.deb | `2836391445ea89bb0f912f3b7b314b0002967de5ed8e5fe53cf91a28d2ca0d21` |

- 各端均发现 255 项测试，未出现失败。Linux 主回归跳过 1 项可选依赖测试，覆盖率 82%，另装运维依赖后 9 项运维测试通过。macOS 跳过 4 项，Windows 跳过 5 项，涉及可选压缩图、身份依赖及操作系统文件权限。完整依赖下的本地 Linux 回归无跳过项。
- 使用从 GitHub 下载的 Linux 包提取引擎。分别用 [0.1](https://github.com/FLAMINGOFF/TraceGraph/commit/ee237503ac8e548dddede728853c6bb644bbad44)、[1.0](https://github.com/FLAMINGOFF/TraceGraph/commit/54f797291430b9967b7ecec0616f7cf85893ca18)、[2.0](https://github.com/FLAMINGOFF/TraceGraph/commit/929f45cd23a453ecbbb99cd161fe06624ce4e6d6)、[3.0](https://github.com/FLAMINGOFF/TraceGraph/commit/77ee2b0e30270fe31ef1dd9f195a01b981e1a282)、[4.0](https://github.com/FLAMINGOFF/TraceGraph/commit/4bcffa4ee5ae35ba40e0c6c78afcd6acd4153c75) 创建旧案，逐一通过原查询、时间修正、双快照、归档恢复与回放检查。九来源合成导入、三引擎协作及 Chromium 联调均通过。
- 安装包对应的应用代码为上述构建提交。随后加入的验证脚本与中英文文档无需重新打包。工作流产物保留 14 天。

## 4.0.0 桌面测试版

3.1 至 4.0 的功能边界见[任务表](TASKS.md)，桌面操作见[调查指南](docs/V4DESK.md)。

![从演示案件核查观测覆盖范围、缺口和冲突](docs/figures/coverage-v4.png)

### 五项优先复测

| 任务 | 3.0 | 4.0 与边界 |
|---|---|---|
| 固定合成集 F1 | 0.5991 | 1.0000。另取混合合法连续读写的压力集，旧版 0.3091，新版 0.2863。正常突发中 914 / 3,333 超过阈值 |
| 约 20% 边缺失的固定合成集 F1 | 0.3878 | 0.8652。换生成方式后去边 F1 为 0.6677，详见[实验方法与消融](docs/V4MODELS.md) |
| 真实数据评分覆盖 | 公开正例前 2,000 条中旧模型可评 539 条 | [同一公开样本](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51881837677)中，sage4 全部弃权，历史转移图可另排 1,987 条，同主体稀有度可评 2,000 条。没有确认负例，无法测量真实分类 F1 |
| 保护案件单次解锁 | 9.293 秒 | 0.881 秒，同一 333,939 条案件。50 个不同编号片段的查询 P95 为 148.15 毫秒。详见[运行与交接](docs/OPERATIONS.md) |
| 独立复核 | 100 对待复核 | 保留盲审、补充一致性度量与审批。尚未收到实际人工票，无法报告人工一致率 |

### 两个独立检验

- 公开正例只证明能否得分。另取 333,939 条未标注 OpTC 记录分 167 页运行，页间不连边。旧版图模型覆盖 46,066 条，新版 6,977 条，历史转移图可另评 191,433 条，同主体活动稀有度可评 329,360 条。对照[模型与评测](docs/V4MODELS.md)，各项分数不能替换或相加。另一组主机的参考日志剔除 32,202 条重叠记录后，独立时间基线覆盖 95.66%。
- 持久流在跨 1,044 个分区的输入上曾因写入上限无法发布。修复后完整写入 10,000 条，另有 1,025 分区的回归测试。常规合成输入的五轮中位数为每秒 16,867 条入队，计入快照构建为每秒 7,060 条。未达到持续 50,000 条每秒，尚未在真实消息代理上测量。

### 可复现检查

- Linux x86_64 和 Python 3.12，启用可选依赖及 NumPy。`python3 -m coverage run --branch --source=tracegraph -m unittest discover -s tests -v` 的 202 项全部通过，语句与分支综合覆盖率 83%。`python3 tools/verify_replay.py` 的 14 组回放与 `python3 -B tools/test_identity.py` 的 11 项身份检查通过。
- `npm run build`、`cargo fmt --check`、`cargo test --locked` 的四项测试、Linux 引擎打包与 `tools/smoke_engine.py` 通过。浏览器联调用合成案件检查桌面界面，没有操作原生系统文件对话框。
- `tools/verify_network.py`、`tools/verify_collaboration.py`、`tools/verify_operations.py` 通过。使用临时测试凭据，核对双向 TLS、身份限制、租户隔离、审批、冷备恢复、更新验签和可复现命令行打包。可选运维工具不随桌面后台自动启动。
- 生成一亿个节点和五亿条边的合成拓扑，单向文件 900,000,032 字节。另在真实 OpTC 上对照 256 次 Rust 和 Python 查询，节点集、边数和截断标记一致。[测量方法和边界](docs/OPERATIONS.md)。
- [GitHub 构建](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51881837701)三端通过。Linux 常规环境通过 201 项、跳过 1 项身份扩展，另在启用可选依赖后通过全部 9 项运维测试。macOS 与 Windows 常规环境均通过 198 项、跳过 3 项索引扩展与 1 项联合身份测试。三个系统均通过 14 组回放、11 项身份规则检查和打包引擎测试。
- 实际下载 Linux 安装包后，从包中取出引擎，通过三进程协作、九种来源、备份与恢复、回放、3.0 案件与两份快照的升级检查。该引擎与本次构建的界面在 Chromium 下完成浏览器联调。另在禁用 site-packages 的 Python 3.12 环境，用命令行包打开演示，验证 10 个事件和 9 条关系，运行四种调查分析和七种扩展模型。
- 当前阶段保留真实部署、独立人工标注和多设备实测任务。任何研究分数都不自动触发处置。

### 三平台验收记录

桌面程序和引擎来自 [收录 V4.0 的提交 3284176](https://github.com/FLAMINGOFF/TraceGraph/commit/3284176f243e5423752334f134d1a4c4f1a8c1f0)。以下三份安装文件来自[同一轮构建](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51881837701)。下载时核对了 GitHub Actions 外层 ZIP 的 SHA-256，再逐个对照[独立试装](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51882806509)中记录的包内文件摘要。

| 安装文件 | 验证记录 | SHA-256 |
|---|---|---|
| TraceGraph_4.0.0_aarch64.dmg | [构建](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51881837701/job/160402745574) · [试装](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51882806509/job/160405906137) | `2ea32061fa40216a3aa72db9eb29d2e6c0d13134c1bfc96983590705052b9484` |
| TraceGraph_4.0.0_x64-setup.exe | [构建](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51881837701/job/160402745223) · [试装](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51882806509/job/160405906280) | `0c6bf1c44889ce8098d9ab2cd71ad689e89b949570b274b5f78c7dd2b043b062` |
| TraceGraph_4.0.0_amd64.deb | [构建](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51881837701/job/160402745419) · [试装](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51882806509/job/160405905912) | `bcdd52747c70490e306f9163319249157d4205d7fd3ac79ae9dfc6d9fa1f50e7` |

三份原生测试包均在独立运行器上通过部署和两次启动。Linux 在临时目录解包，未更改系统软件包数据库。每次重放同一查询得到 10 个事件和 9 条边。运行环境未验证发布者签名或 Apple 公证。最后一次提交仅更新文档和验收记录。

## 3.0.0 桌面测试版

2.1 至 3.0 范围见[任务表](TASKS.md)。保留 2.0 及更早版本在下文的历史记录。

- Linux x86_64、Python 3.12。本地在构建依赖以外启用 NumPy 与 coverage，运行 `python3 -m coverage run --branch --source=tracegraph -m unittest discover -s tests -v` 和 `python3 -m coverage report`。160 项通过，语句与分支合计覆盖率 84%。14 组回放、11 项身份测试、3 项 Rust 测试通过。CLI 在禁用 site-packages 时运行演示和合成基准成功。
- 先用 2.0 引擎创建加密的五条记录，再用 3.0 解锁。禁用完整归档读取后仍可查到全部五条。测试覆盖分页边界、不同字节对齐、密文页替换、缺失筛选块、会话撤权与旧快照回查。
- 在 333,939 条真实记录上，解锁后第一次取一条耗时 13.24 毫秒，不同编号片段 50 次 P95 为 334.55 毫秒。保护成本 33.60 秒，解锁 9.29 秒。[实测方法与局限](docs/V3.md)。
- GraphSAGE 固定合成集 F1 从 0.5153 提升至 0.5991，召回率从 95% 降至 83.13%。新增 160 图确认集 F1 从 0.5121 提升至 0.6022。100 对独立评审任务已准备，人工票数为 0。[评估方法](docs/RESEARCH.md)。
- `python3 tools/verify_collaboration.py` 和 `python3 tools/verify_network.py` 在 Linux 通过。同机双客户端验证双向 TLS、笔记、权限和撤权。桌面 Chromium 流程使用真实 Python 引擎，文件选择框由测试桥代替。模型调用只验证模拟响应和本地回退。尚无跨设备、真实模型载入或发布签名验证。
- 用同一份 25 日原始分片在新目录按默认列式配置重建，快照编号一致。核验来源和索引后，用种子 9216 重建抽样，A、B 两份各 100 个代号与证据摘要相符。未填写任何真实样本。独立浏览器测试用合成表完成导出、草稿恢复和检验，六种模型的看板成功渲染。浏览器复核表是独立工具，不包含在原生安装包中。
- [外部正例任务](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51876825062/job/160386601865)解析 313,018 条唯一正例，前 2,000 条中提示 539 条、未评分 1,461 条。没有确认负例，不报告真实 F1。
- [三平台构建](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51876824966)均通过。Linux 完整运行 160 项测试，覆盖率 84%，另用独立环境运行 4 项图索引测试。macOS 和 Windows 均通过 157 项，各跳过 3 项需要可选 NumPy 的索引构建测试。各平台的 14 组固定回放、11 项身份测试及冻结引擎测试通过。
- 解包 GitHub 生成的 Linux DEB，对同一二进制运行三进程协作与 Chromium 桌面测试。分别将 `tools/verify_upgrade.py` 的 `--legacy` 指向 [0.1](https://github.com/FLAMINGOFF/TraceGraph/tree/ee237503ac8e548dddede728853c6bb644bbad44)、[1.0](https://github.com/FLAMINGOFF/TraceGraph/tree/54f797291430b9967b7ecec0616f7cf85893ca18) 和 [2.0](https://github.com/FLAMINGOFF/TraceGraph/tree/929f45cd23a453ecbbb99cd161fe06624ce4e6d6) 的源码。九种来源、证据、报告、备份还原、列存对账、查询回放、旧案校时和双快照恢复均通过。

### 三平台验收记录

桌面程序和引擎来自 [收录 V3.0 的提交 804f977](https://github.com/FLAMINGOFF/TraceGraph/commit/804f977bbe531274e03b9f306418bba647e32047)。以下三份安装文件来自[同一轮构建](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51876824966)。下载时核对了 GitHub Actions 外层 ZIP 的 SHA-256，再逐个对照[独立试装](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51877834177)中记录的包内文件摘要。

| 安装文件 | 验证记录 | SHA-256 |
|---|---|---|
| TraceGraph_3.0.0_aarch64.dmg | [构建](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51876824966/job/160386602174) · [试装](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51877834177/job/160389909016) | `f6e4bd8b585c2febc2779aea479fc98904f4369f29b83762c7209d2e81c60de1` |
| TraceGraph_3.0.0_x64-setup.exe | [构建](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51876824966/job/160386602289) · [试装](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51877834177/job/160389908578) | `15b7a39c068e7c9e8004a2b3206729f3ba4308914848cab04240283313688343` |
| TraceGraph_3.0.0_amd64.deb | [构建](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51876824966/job/160386601814) · [试装](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51877834177/job/160389908939) | `403a9ac401735f194ba77152043e20342578fbd0cb22f3d45c5ea45a2d0fc1a4` |

三份原生安装文件均在新环境完成安装和两次启动。每次重放同一查询得到 10 个事件和 9 条边。运行环境未验证发布者签名或 Apple 公证。此后的复核页、独立看板样式和文档改动未修改桌面端和引擎。

## 2.0.0 桌面测试版

1.1 至 2.0 合并开发。保留旧版查询、案件和合成演示。版本范围见[任务表](TASKS.md)。

- Linux x86_64、Python 3.12，依赖见 `requirements-build.txt`，测试另装 NumPy 2.3.5 和 coverage 7.10.7。125 项测试全部通过。运行 `python3 -m coverage run --branch --source=tracegraph -m unittest discover -s tests -v` 和 `python3 -m coverage report`，语句与分支合计覆盖率 85%。GitHub Linux 作业的 coverage.xml 中语句覆盖率为 87.52%（4,025 / 4,599），分支覆盖率为 77.62%（1,509 / 1,944）。14 组固定回放、11 项身份检查全部通过。禁用 site-packages 运行标准库回放和独立 CLI 演示通过。
- 故障测试覆盖磁盘空间错误注入、子进程在提交前退出、初次转换取消、成员撤销、签名包改动、文件轮转和监测重试。未测试物理断电、存储介质损坏和所有文件系统的崩溃持久性。
- 生产前端与真实 Python 引擎通过 Chromium 工作流。浏览器模拟原生对话框和桥接，覆盖 3D 回放、加密与权限、时间线、反事实、文件跟随、模型、签名、插件和问答。打包引擎通过 IPC 自检。Rust 测试 2 项通过。
- [两份公开 OpTC 分片](docs/FIELD.md)共导入 1,233,865 条，两个独立案件均通过来源核验、列存对账和重复查询检查。200 条抽样原文全部一致。没有真实逐事件人工标签。模型准确性依据见[合成留出实验](docs/MODELS.md)。
- [一亿行六列合成数据](docs/STREAMING.md)已实际写入并复核时间窗口结果。未实测一亿条原始日志全量解析与建图。助手使用内置检索与模拟模型输出测试，尚未联测真实 Ollama 权重。
- 团队版在本地案件库中按身份切换。未提供远程协作服务器。三维回放存储镜头与事件序号。加密案件运行时需要临时明文空间，正式数据请先阅读[操作边界](docs/TEAM.md)。未使用发布者证书或 Apple 公证。

### 三平台验收记录

桌面程序和引擎来自 [收录 V2.0 的提交 3052d32](https://github.com/FLAMINGOFF/TraceGraph/commit/3052d32728ef81eb03d6f28726b8d5c9bd093c94)。以下三份安装文件来自[同一轮构建](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51870813526)。下载时核对了 GitHub Actions 外层 ZIP 的 SHA-256，再逐个对照[独立试装](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51872045898)中记录的包内文件摘要。

| 安装文件 | 验证记录 | SHA-256 |
|---|---|---|
| TraceGraph_2.0.0_aarch64.dmg | [构建](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51870813526/job/160367331428) · [试装](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51872045898/job/160376859478) | `add53da770580afa373b49c7dfdae0f706a53ad75915de309e53809e24038cff` |
| TraceGraph_2.0.0_x64-setup.exe | [构建](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51870813526/job/160367331637) · [试装](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51872045898/job/160376861177) | `646c31a46119addd38b18640f02d8e089a9c033806f0be8528bcb095faf6cc54` |
| TraceGraph_2.0.0_amd64.deb | [构建](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51870813526/job/160367331825) · [试装](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51872045898/job/160376860700) | `0a773222c1c6ad9a2f240ce1689c8c1b68f2d13f333908eac06f6c6cbabc036c` |

三个平台的打包引擎、14 组固定回放和 11 项身份检查均通过。Linux 含 NumPy 的环境通过 125 项 Python 测试。Windows 和 macOS 各通过 122 项，另 3 项压缩索引测试因未安装 NumPy 跳过。Linux 还在隔离的 NumPy 环境中单独通过 4 项索引测试。

试装使用新建的 GitHub 托管运行器。首次运行时 macOS 作业排队 15 分钟后被取消，单独重试时使用原 DMG 并通过。各端首次及再次启动原生程序后均生成查询记录，重放得到 10 个事件、9 条关系且未截断，查询编号、快照编号和摘要一致。Linux 使用虚拟显示。未测试个人实机的离线安装、卸载或系统发布者信任。安装包没有正式的发布者签名和 Apple 公证。

### 兼容性及多人协作

使用 [0.1.0](https://github.com/FLAMINGOFF/TraceGraph/tree/ee237503ac8e548dddede728853c6bb644bbad44) 及 [1.0.0](https://github.com/FLAMINGOFF/TraceGraph/tree/54f797291430b9967b7ecec0616f7cf85893ca18) 创建合成案件及演示查询。在本地构建和 GitHub 构建的两份 Linux DEB 中各提取独立引擎，分别运行[升级复核](docs/DESKTOP.md)。九种来源、旧查询回放、时间调整后的快照差异、加密归档恢复、两版历史与列存校验全部通过。两份引擎也各自与生产前端完成 Chromium 测试，原生选择器和窗口桥接由测试适配器提供。

源码和两份 Linux 引擎均运行了[三进程协作检查](docs/TEAM.md#验证多个进程同时协作)。三个活动成员同时写入的 30 条笔记全部保存，撤销其中一名分析员后，该进程下一次请求被拒绝。保留的分析员追加第 31 条笔记，审计计数和完整性验证通过。约 624 MiB 案件的实际加密开销见[迁移单次测试](docs/FIELD.md#加密迁移单次测试)。

使用 `python3 tools/build_cli.py` 另行生成便携 CLI。逐个比对压缩包内 Python 源码和仓库文件，再从空工作目录禁用第三方包运行演示、原查询及重放、问答、六模型、反事实排序，均通过。可选的 PyNaCl、列存和文档依赖需另行安装。

## 1.0.0 桌面验收版

0.2 至 1.0 的功能合并开发，版本号用于标明功能范围。详细内容见 [任务表](TASKS.md)、[操作手册](docs/WORKBENCH.md)和[分析说明](docs/ANALYTICS.md)。

- 在 Linux x86_64、Python 3.12.16 下安装 requirements-build.txt。另用 NumPy 2.3.5 测试可选压缩索引。执行下文三条回归命令，单元与集成 77/77、冻结回放 14/14、身份规则 11/11 全部通过。禁用第三方包运行回放通过，独立 CLI 演示为 10 个事件、9 条边。
- [公开小切片](docs/STORAGE.md#外部小样本检查)用新解析器导入 100 条，回查 100 条且 DuckDB 对账通过。独立 OpTC 评估器使用合成场景测试，真实留出场景及独立复核表尚缺。
- TypeScript、前端生产构建和 Rust 引擎重启测试通过。Chromium 使用真实本地引擎与模拟的原生对话框，覆盖 1024、1440、2200 像素宽度、时间播放、路径、校时、规则、引用、案件对比、审计、归档恢复和报告。冻结引擎独立测试覆盖 EVTX、列存、规则、模型排序、离线问答、加密与文档导出。
- 实际测量 [百万条合成日志](docs/BENCHMARK.md)和[独立压缩拓扑](docs/ADJACENCY.md)。两者的工作负载不同。未验证千万、亿级原始日志全量导入和完整界面延迟。
- 发布者签名及 Apple 公证所需身份未提供。原生断网、无开发环境、低磁盘空间、卸载、实机 Ollama 和人工真值验证仍待完成。

### 1.0.0 安装包和验证范围

以下安装文件均来自 [d564514](https://github.com/FLAMINGOFF/TraceGraph/commit/d56451420c4ccb09e82c37fa1f5a183983445e3d) 的[同一次构建](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51865827496)。三个平台各运行 77 项 Python 测试，其中 74 项通过、3 项可选索引测试因打包环境未装 NumPy 而跳过。Linux 另在 NumPy 环境通过 4 项索引测试。三端各通过 14 组固定回放、11 项身份规则检查和打包引擎测试。

[独立启动验证](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51866667597)使用新建的 GitHub 托管运行器。每个平台两次打开原生窗口，都要产生新的查询文件，两次的查询编号、快照和结果摘要相同。安装目录内的引擎再次重放，返回 10 个事件、9 条边且未截断。下载时比对了 Actions 归档 SHA-256，下表后的摘要对应解包后的文件，逐项与试装日志一致。

| 目标平台 | 构建 | 独立测试 |
|---|---|---|
| macOS Apple Silicon | [DMG](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51865827496/job/160351214866) | [挂载、复制、弹出、两次启动及重放](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51866667597/job/160353911753) |
| Windows x64 | [NSIS](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51865827496/job/160351214946) | [安装、两次启动及重放](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51866667597/job/160353911831) |
| Ubuntu 24.04 x64 | [DEB](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51865827496/job/160351214662) | [解包、虚拟显示下两次启动及重放](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51866667597/job/160353911492) |

```text
52c879aeb09fe865374244d8db5a0d5c334f20a4b956f8a745de5310626469a9  TraceGraph_1.0.0_aarch64.dmg
950fd53ae4a77244bcf48e6d002cefc3bd330296ce583ca254eb09c87c7566ff  TraceGraph_1.0.0_x64-setup.exe
c0006fbc763abacd848d1173b698dff57123b8b8968b8516e679ec2082a2ce5a  TraceGraph_1.0.0_amd64.deb
```

Linux 下载件还通过了[混合来源与升级测试](docs/DESKTOP.md#旧案和混合来源复核)、打包引擎独立测试和三种宽度的 Chromium 交互测试。验证了同一案件内 9 类新增来源的证据、列存、报告校验和及加密还原。旧版合成案件经校时产生新快照后，两版快照一同打包还原，旧查询仍能复现。使用旧版程序时请先备份，测试未覆盖所有历史案件和第三方日志变体。

以上是无发布者签名的验收包。Linux 流程未执行系统级安装。运行器可联网且含开发工具。未发布带签名的正式发行版，未完成 Apple 公证。不同构建可能产生不同摘要。

## 0.1.0 历史记录

版本 0.1.0。已实现本地研究预览版。原始范围见 [TASKS.md](TASKS.md)。以下只记录已执行的检查。未打勾的验收项保留待测。

| 阶段 | 已执行且退出码为 0 | 尚缺条件 |
| --- | --- | --- |
| M1 离线回放 | 冻结协议 14/14，另有 10 项独立回放测试。禁用第三方包后可单独回放。 | 仅覆盖规范化投影 |
| M2 数据接入 | 存储测试 14/14，包括中断恢复、冲突隔离、抽查 50 行和列存核对。公开 eCAR 小切片 100/100 回查。 | 官方数据分片的多源联测 |
| M3 持久化查询 | 图测试 10/10，含 14 组回放对照、主机隔离、严格模式、边预算和网络匹配。 | 真实跨传感器数据的独立校验 |
| M4 桌面工作台 | 前端构建、浏览器交互、引擎通信、Rust 重启和 Apple Silicon 原生试装及两次启动通过。 | Mac 断网、无开发环境和原生文件对话框待测，Linux 无图形会话 |
| M5 实验与发布 | 完成三种方法、两组种子、八种条件的合成评估，另测百万条持久化导入。Windows x64 已打包、试装和重放。 | OpTC 独立留出实验、签名和公证 |
| 端到端 | 服务测试 6/6，覆盖双向查询、续查、旧快照复核、篡改拦截、跨案件、取消和 IPC 协议。 | 系统级磁盘满、安装卸载和原生窗口取消待测 |

## 0.1.0 安装包核验

[独立试装记录](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51863104644)使用全新的 GitHub 托管运行器。Mac 从磁盘映像复制应用后弹出映像，Windows 运行 NSIS 安装程序。两个平台分别启动原生窗口两次，两次都写出了新的调查记录，查询编号、快照和结果摘要一致。再由安装目录内的引擎重放，均得到 10 个事件、9 条边，无截断。构建时各自通过 40 项测试、14 组回放、11 项身份测试和冻结引擎测试。

| 测试包 | 对应构建 | 实测范围 |
| --- | --- | --- |
| TraceGraph_0.1.0_aarch64.dmg | [e745a09](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51861407776/job/160337018438) | [Apple Silicon 试装、重开和重放通过](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51863104644/job/160342449983) |
| TraceGraph_0.1.0_x64-setup.exe | [8606d12](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51862136148/job/160339353078) | [Windows x64 试装、重开和重放通过](https://github.com/FLAMINGOFF/TraceGraph/actions/runs/51863104644/job/160342449704) |
| TraceGraph_0.1.0_amd64.deb | 8606d12 的 Linux 本机构建 | 解包、引擎和浏览器交互通过，未在图形桌面安装 |

两个原生安装包使用相同的业务代码。后一次构建调整了 Rust 依赖锁，增加了试装检查和文档。这里列出的摘要对应实际试装的文件。重新构建的时间戳等元数据可能不同。运行器带有开发工具并可联网，不能据此认定无 Python、断网、系统信任提示或安装卸载已通过验收。未使用发布者证书签名或 Apple 公证。

```text
67aa3fd1f7f351277cc1bdd0317875671910861ee7a76407126db38559f2fffc  TraceGraph_0.1.0_aarch64.dmg
331a1a5e607d62522c82465bb6e634e3965f1a8bbeba4bcfce784863a4dedbe8  TraceGraph_0.1.0_x64-setup.exe
7f60b8e31eacc88e6a931c49346566e15507ef1541a94ebdb008900a87214a6f  TraceGraph_0.1.0_amd64.deb
```

## 复现检查

在 Linux x86_64、Python 3.12.16 环境安装 `requirements-build.txt`，仓库根目录执行以下检查。首三项分别通过 40/40、14/14 和 11/11。

```bash
python3 -m unittest discover -s tests -v
python3 tools/verify_replay.py
python3 -B tools/test_identity.py
python3 tools/build_cli.py
python3 tools/build_engine.py
python3 tools/smoke_engine.py
```

桌面层按[构建步骤](docs/DESKTOP.md)运行 `npm ci`、`npm run build`、`cargo test --locked` 和 `npm run tauri -- build --ci --bundles deb -- --locked`。初次编译遇到宏版本不匹配。第一轮 Apple Silicon 生成了 DMG，Windows 在图标生成阶段找不到函数。为使代码生成与 Tauri 2.11.6 保持兼容，将 tauri-macros、tauri-codegen 和 tauri-build 同步锁定为 2.6.3。跨平台构建和独立试装的实际状态见 [Actions](https://github.com/FLAMINGOFF/TraceGraph/actions)。Rust 通信测试首次假设固定测试产物路径，改为按编译目标定位打包引擎后通过 1/1。Linux 本机链接已安装的 GTK 和 WebKitGTK，共享库的 pkg-config 元数据在临时构建目录中按本机库生成。

用 `dpkg-deb -x` 解出产物，逐字节比对引擎，再用 `python3 tools/smoke_engine.py <解出引擎>` 和 `python3 desktop/tests/browser_smoke.py` 复测。后者以 `TRACEGRAPH_ENGINE` 指向解出的引擎。测试覆盖 1024、1440、2200 像素宽度，含遮盖、显示、重新遮盖、搜索、正反向查询、继续、重放、证据、导出、重载和案件切换。虚拟显示服务无法建立本地套接字，Linux 原生图形流程尚未跑通。浏览器测试使用本地编译资源，替代 Tauri 窗口和文件选择器。

## 结果解释

- [外部样本核对](docs/STORAGE.md)只验证有限输入的兼容性。没有从第三方日志中挑选真值，也没有提交外部日志。
- [存储基准](docs/BENCHMARK.md)的 100 万条合成输入在 90.432 秒内导入并建图，峰值 RSS 为 248.4 MiB。300 次预热查询中 294 次达到深度上限，不能将其延迟当作完整溯源速度。
- [合成评估](docs/EVALUATION.md)给出参考边和噪声定义。未声明的时钟偏移使原始版本边召回率中位数下降至 50%。使用真实数据前应查明校时误差。
- 当前仅提供全查询脱敏报告、命令行历史快照重放。图形界面尚无自选路径报告、历史快照管理或案件删除。证据副本未加密，依赖本机账户与磁盘保护。
- 下一轮先在无开发环境的目标机实测断网安装、取消、重开和原生文件对话框，再用获授权的多源 OpTC 留出片段进行人工核验。所有 Git 写入依照[身份检查流程](docs/GITHUB.md)执行。
