# TraceGraph 实测记录

版本 0.1.0。已实现本地研究预览版。原始范围见 [TASKS.md](TASKS.md)。以下只记录已执行的检查。未打勾的验收项保留待测。

| 阶段 | 已执行且退出码为 0 | 尚缺条件 |
| --- | --- | --- |
| M1 离线回放 | 冻结协议 14/14，另有 10 项独立回放测试。禁用第三方包后可单独回放。 | 仅覆盖规范化投影 |
| M2 数据接入 | 存储测试 14/14，包括中断恢复、冲突隔离、抽查 50 行和列存核对。公开 eCAR 小切片 100/100 回查。 | 官方数据分片的多源联测 |
| M3 持久化查询 | 图测试 10/10，含 14 组回放对照、主机隔离、严格模式、边预算和网络匹配。 | 真实跨传感器数据的独立校验 |
| M4 桌面工作台 | 前端构建、浏览器交互、冻结引擎通信和 Rust 进程重启通过。生成 Linux x86_64 deb。 | 无图形会话，原生窗口、文件选择器和 Apple Silicon 离线安装待验证 |
| M5 实验与发布 | 完成三种方法、两组种子、八种条件的合成评估，另测百万条持久化导入。 | OpTC 独立留出实验、Windows x64 原生安装、签名和公证 |
| 端到端 | 服务测试 6/6，覆盖双向查询、续查、旧快照复核、篡改拦截、跨案件、取消和 IPC 协议。 | 系统级磁盘满、安装卸载和原生窗口取消待测 |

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

用 `dpkg-deb -x` 解出产物，逐字节比对引擎，再用 `python3 tools/smoke_engine.py <解出引擎>` 和 `python3 desktop/tests/browser_smoke.py` 复测。后者以 `TRACEGRAPH_ENGINE` 指向解出的引擎。测试覆盖 1024、1440、2200 像素宽度，含遮盖、显示、重新遮盖、搜索、正反向查询、继续、重放、证据、导出、重载和案件切换。虚拟显示服务无法建立本地套接字，原生图形流程尚未跑通。浏览器测试使用本地编译资源，替代 Tauri 窗口和文件选择器。

## 结果解释

- [外部样本核对](docs/STORAGE.md)只验证有限输入的兼容性。没有从第三方日志中挑选真值，也没有提交外部日志。
- [存储基准](docs/BENCHMARK.md)的 100 万条合成输入在 90.432 秒内导入并建图，峰值 RSS 为 248.4 MiB。300 次预热查询中 294 次达到深度上限，不能将其延迟当作完整溯源速度。
- [合成评估](docs/EVALUATION.md)给出参考边和噪声定义。未声明的时钟偏移使原始版本边召回率中位数下降至 50%。使用真实数据前应查明校时误差。
- 当前仅提供全查询脱敏报告、命令行历史快照重放。图形界面尚无自选路径报告、历史快照管理或案件删除。证据副本未加密，依赖本机账户与磁盘保护。
- 下一轮先在目标机实测安装、断网、取消、重开和原生文件对话框，再用获授权的多源 OpTC 留出片段进行人工核验。所有 Git 写入依照[身份检查流程](docs/GITHUB.md)执行。
