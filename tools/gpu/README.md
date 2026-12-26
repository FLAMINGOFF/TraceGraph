# 5.0 可选 GPU 拓扑试验

此工具在本机读取已经构建的 `TGCSR001` 拓扑，只计算从一个序号出发、在给定跳数内每个顶点的最短距离。它不读取事件内容，不修改案件，也不重建取证路径。节点编号只对给定的快照有效。默认只用 CPU。命令需从仓库根目录运行。

```sh
python3 tools/gpu/test_frontier.py -v
python3 tools/gpu/frontier.py --demo
python3 tools/gpu/frontier.py --demo --backend metal
python3 tools/gpu/frontier.py --demo --backend cuda
```

- Metal 分支适用于装有 Apple 开发工具、Swift 和可用 Metal 设备的 macOS，调用 `/usr/bin/xcrun swift` 运行仓库内的 `Frontier.swift`。可先执行 `xcrun swiftc -typecheck tools/gpu/Frontier.swift`。程序将数值数组经标准输入传给本机 Swift 进程，检查字节数、行偏移与目标边界。着色器为固定源码。不开启网络服务。
- CUDA 分支需另在独立环境安装与本机 CUDA 配套的 CuPy、NumPy 和驱动，使用固定源代码的 `RawKernel`。这些 GPU 实验依赖不随桌面测试包发布。没有设备时不会将 CPU 结果标为 GPU 结果。
- 两者均按层并行扫描，使用原子最小值去重，后一层等待前一层完成。每次自带完整 CPU 对照。只要任一顶点距离不一致，命令以失败退出。`matched` 仅在硬件结果与 CPU 逐点相同时为真，CPU 单独运行时为空。
- `--demo` 的七节点图含并行汇合和孤立点。默认起点与六跳下各层应为 `[1,2,2,1,0,0,0]`，有一个未访问顶点。

## 复核已有索引

先按[构建说明](../../docs/OPERATIONS.md)生成私有索引并独立保留快照编号及清单摘要。以下的 5,000 是例子，上界不得超过实际顶点总数。

```sh
python3 tools/gpu/frontier.py --index /private/index --case Lab \
  --digest "$DIGEST" --snapshot "$SNAPSHOT" --lo 0 --hi 5000 \
  --seed 175 --direction backward --strict --hops 6 --backend cpu
```

将 `cpu` 换成 `metal` 或 `cuda` 即可在对应硬件上对照同一请求。`--seed` 是索引中的绝对序号。窗口为左闭右开，移除所有穿过窗口之外的边。`--strict` 排除同一主体的候选关系。跳数上限 100。图索引、映射文件和方向均会核验，转换前后复查清单。应使用受信任的只读副本，摘要必须由独立保管人核对。程序只输出每层计数、未访问数量、计算时间和一致性，不输出原始编号。

单次最多展开 400 万节点和 2,400 万条边，扫描量上限 4,800 万条边。需要足够的系统和显存空间。当前只有受限窗口在 GPU 计算，主机负责解码，无法从一个窗口推断跨分区的最短距离。`backend_ms` 包含数据传输、后端启动及可能的编译开销，不包含索引校验或 CPU 对照。

本轮 Linux 运行了四项 CPU 测试，包括 224 组不同方向、范围、严格模式、起点及深度的结果与原有读图器逐点对照。另检查空图行、重复边、无效输入、清单变化及不一致结果拦截。本机没有 Swift、Metal 或可用的 CuPy 后端。尚未在实际 GPU 上验证正确性或吞吐量，不能据此宣称加速。
