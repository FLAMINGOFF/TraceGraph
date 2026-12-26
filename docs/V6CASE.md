# 从证据到复核

6.0 仍然只处理有权检查的离线副本。工作台按 `Alt+C` 打开[调查指挥中心](V6DESK.md)。按 `Alt+W` 查看证据可靠性、模型比较和告警交接。图和模型都不能单独证明谁做了某件事。

## 证据可靠性

![演示案件的候选边、共同来源与路径可用性](figures/reliability-v6.png)

```bash
python3 -m tracegraph insight --case Demo-01 --run "$run" --section reliability --samples 4096 --loss .05 --prior .50
python3 -m tracegraph insight --case Demo-01 --run "$run" --section panel --question '网络 host=OPS-02'
```

起点沿查询方向遍历，最短距离最远的一个可达观测为比较终点，同距取编号最小者。最多 256 条观测、64 跳、32 条路径，反查至多展开 4096 步。`limited` 表示范围不完整。没有非空路径时 `defined=false`，不解释分值。

1. 从快照来源表读取传感器、流标识和重复归一化记录。共享任一种来源依据的文件按连通分量合并。无法确认传感器的来源保守合并，不把文件份数当作独立佐证数。
2. 每个来源组共享一个可用性变量，每条进程顺序边有一个候选变量。时间重叠时按观测区间均匀采样，同一事件只抽一次时钟值。每次仿真复用全部路径的共同变量，避免多条路径重复加分。
3. 比较是否存在可用路径、去掉全部进程候选后是否仍有路径、逐组强制失效后减少多少。最小来源集只在本轮至少一次支持路径的组合上计算。区间是 95% Wilson 抽样区间，不覆盖遗漏来源、先验偏差或未建模的共同失效。
4. 在 Demo-01 七跳回溯中，2 份来源只形成 1 组。设候选先验为 1、失效率为 0 时可达率为 1，去掉候选后为 0。没有独立证据可以把进程内顺序确认为内容传递。

## 当前查询的本地检索

`panel` 的内存索引只使用当前过滤后的至多 4096 条观测。按 64 条分段，稀疏词频与逆文档频率向量做余弦检索。四轮邻域传播每轮保留 70% 的原查询权重，进程候选权重为其他关系的四分之一。检索可双向扩展上下文，有向证据判断仍由原图负责。保留前 12 条命中，逐条检查来源行，另行标明原件摘要是否已核验。

最多三个本机服务并行复核。默认禁用，遮盖时不调用。只有主动打开联合复核模型选项才向回环地址发送本地类别、观测数、关系数、候选数和未解数。早期 `agent` 模式仍会发送提问文本，请勿输入敏感信息。服务本身应离线运行。模型只能建议排序，类别、优先级不一致或超时时沿用本地规则。耗时属于运行记录，不应当作证据标识。

```bash
export TRACEGRAPH_AGENT_MODELS='deepseek:local-r1,openai:local-small'
export TRACEGRAPH_DEEPSEEK_PORT=8081 TRACEGRAPH_OPENAI_PORT=8082
export TRACEGRAPH_AGENT_TIMEOUT=30
python3 -m tracegraph insight --case Demo-01 --run "$run" --section panel --question timeline --unmask --model
```

兼容端点固定为 `127.0.0.1` 和 `/v1/chat/completions`。也接受 `mlx:`、`glm:` 及各自的端口变量。默认 8 秒，可设置 1–180 秒的套接字超时。Ollama 仍使用原生协议。适配器名称不说明实际运行的权重。

## 真权重测试

在独立 Python 3.12 环境中安装 `llama-cpp-python==0.3.16`，CPU 两线程，单模型上下文 1024。手工准备 [R1 蒸馏版](https://huggingface.co/bartowski/DeepSeek-R1-Distill-Qwen-1.5B-GGUF/tree/9cc28b17e86fa2415fcb070f8ee5ec27c965aa61) 与 [SmolLM2](https://huggingface.co/bartowski/SmolLM2-360M-Instruct-GGUF/tree/7be6f65f1db715fe5dc5a4634c0d459b4eed42ec) 的 Q4_K_M 文件。工具校验摘要后才加载。软件不附带权重，也不会自动下载。

```bash
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=2
python3 tools/verify_inference.py --chat \
 --weight "$MODELS/DeepSeek-R1-Distill-Qwen-1.5B-Q4_K_M.gguf" 1741e5b2d062b07acf048bf0d2c514dadf2a48f94e2b4aa0cfe069af3838ee2f \
 --weight "$MODELS/SmolLM2-360M-Instruct-Q4_K_M.gguf" 2fa3f013dcdd7b99f9b237717fa0b12d75bbb89984cc1274be1471a465bac9c2
```

初次在默认批线程配置和 8 秒限制下均超时。限定推理与批处理线程后，将测试超时单独设为 180 秒。两种提示方式均获得 6/6 个可解析的语法约束结果。普通补全有 2/6 个类别与本地规则相同。使用 `--chat` 时，R1 蒸馏版为 0/3，SmolLM2 为 3/3。应用未用分歧结果重排。时间线、网络、缺口三轮联合复核分别用时 5.57、2.36、2.16 秒，分别核验了 10、10、7 条原件记录。第一次加载模型另用约 2.79 和 0.46 秒。输入已含本地类别，这只是接口、路由、回退与证据核验测试，无法测量独立推理准确率。未测试完整 DeepSeek、GLM、MLX 或 GPU。

### 只输入问题的分类测试

将上方命令中的 `--chat` 换成 `--questions`，通过与调查助手相同的本地适配器，对 9 种意图逐一输入中英文各一道合成问题。只有问题字符串和统一指令进入模型，预期类别在推理结束后用于比对。以下是每一方单独建议与预设类别相同的次数。

| 方法 | 英文 | 中文 | 合计 |
|---|---:|---:|---:|
| 内置规则 | 7/9 | 9/9 | 16/18 |
| R1 Distill Qwen 1.5B | 2/9 | 4/9 | 6/18 |
| SmolLM2 360M | 3/9 | 5/9 | 8/18 |

问题清单公开在[验证程序](../tools/verify_inference.py)，逐项判断见[测试记录](../verification/v6-lab.json)。这 18 道题没有人工独立复标，未测试答案质量或复杂多轮案件。没有依据这组结果放宽模型权限或变更分类规则。

## 取证副本转换

```bash
umask 077
python3 -m tracegraph.artifacts map > "$PRIVATE/map.json"
python3 -m tracegraph.artifacts usn "$PRIVATE/journal.bin" --host PC1 --scope VolumeA > "$PRIVATE/import.jsonl"
python3 -m tracegraph import --case Inventory --source plugin "$PRIVATE/import.jsonl" --plugin "$PRIVATE/map.json"
```

每次读取至多 128 MiB、输出至多 10 万个观测。每份输入必须是独立普通文件。出错时拒绝整批，不输出部分列表。请使用独立的新目录，保留源副本、映射、派生 JSONL 和导入时的源摘要。`--offset-us` 为显式有符号修正，最大一天。不要在导入时重复校时。主机与范围由操作者提供。名称、URL 等用摘要代替，仍可能通过字典匹配识别。派生事件不能代替原始取证证据。

| 输入 | 范围与限制 |
|---|---|
| `prefetch` | 未压缩 SCCA 的已知 17、23、26、30、31 头布局，最多八个时间槽。拒绝 MAM、未知布局和截断副本。参考 [SCCA 格式](https://github.com/libyal/libscca/blob/main/documentation/Windows%20Prefetch%20File%20%28PF%29%20format.asciidoc) |
| `mft` | 从记录 0 开始的完整记录序列，检查 FILE 修复数组，读取驻留标准信息和文件名时间。默认记录 1024 字节、扇区 512。只记录分配标志，不恢复内容 |
| `usn` | 对齐的 [V2](https://learn.microsoft.com/windows/win32/api/winioctl/ns-winioctl-usn_record_v2) 或 [V3](https://learn.microsoft.com/windows/win32/api/winioctl/ns-winioctl-usn_record_v3) 记录，保留原因掩码。仅同主机、同卷和完整文件引用可比较 |
| `amcache`、`shimcache` | UTF-8 标准化 CSV，表头 `Path,LastModifiedUTC`，时间使用带时区的 ISO 格式。清单修改时间不能证明执行 |
| `volatility`、`journal` | 进程树 JSON 或 journal JSONL 的时间与作用域字段，缺时间不猜测。裸内存和二进制 journal 应先在受控环境导出 |
| `chromium`、`firefox` | 仅接受已合并 WAL 的独立 SQLite 副本。反序列化到内存，只读访问访问记录时间与地址摘要。无痕访问、已删除记录或未落盘内容不在范围内 |

本轮使用合成副本验证，未拿真实设备残留数据做司法取证验收。磁盘分区、快照变化和注册表键对照沿用 [5.0 取证入口](V5CASE.md)。
