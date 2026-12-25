# TraceGraph 桌面端构建与复核

版本 1.0.0。按目标系统分别构建。源码开发需要 Python 3.12、Node.js 22、npm、稳定版 Rust 和 [Tauri 2 本机编译依赖](https://v2.tauri.app/start/prerequisites/)。安装包内置引擎，运行时使用本机 WebView。开发时下载依赖需要网络。

## 在仓库根目录构建

使用一个新建的 Python 虚拟环境。macOS 和 Linux 可运行 `python3 -m venv .venv` 后执行 `source .venv/bin/activate`。Windows PowerShell 可运行 `py -3.12 -m venv .venv` 后执行 `.\.venv\Scripts\Activate.ps1`。下列命令均在激活的环境中执行。

```bash
python -m pip install -r requirements-build.txt
python tools/build_engine.py
python tools/smoke_engine.py
cd desktop
npm ci --no-audit --no-fund
npm run build
```

在 `desktop` 目录按平台选择一条命令。安装产物在 `src-tauri/target/release/bundle` 下。安装包用于本机测试，未配置开发者证书、Apple 公证或 Windows 代码签名。

| 目标平台 | 构建命令 | 本机条件 |
| --- | --- | --- |
| Apple Silicon | `npm run tauri -- build --ci --bundles dmg -- --locked` | ARM64 Python、Rust 和 Node，Xcode 命令行工具 |
| Windows x64 | `npm run tauri -- build --ci --bundles nsis -- --locked` | MSVC 和 Windows SDK，运行时需已安装 WebView2 |
| Linux x86_64 | `npm run tauri -- build --ci --bundles deb -- --locked` | GTK 3、WebKitGTK 4.1 和相应开发库 |

`npm run tauri -- dev` 只用于本机开发，Vite 绑定回环地址。打包版从应用资源加载前端。直接双击 `dist/index.html` 无法启动本地引擎。修改 Python 后须重新执行 `tools/build_engine.py` 并重新打包。

没有编译工具时可以只在仓库根目录运行 `python tools/build_cli.py`，将 `build/TraceGraph-CLI.pyz` 复制到有 Python 3.11+ 的电脑。用 `python3 TraceGraph-CLI.pyz demo` 启动合成案件，后续用 `python3 TraceGraph-CLI.pyz` 代替 README 中的 `python3 -m tracegraph`。此包只含项目 Python 代码。列存、EVTX 二进制、YAML、加密、PDF 和 DOCX 等功能需要另装 requirements.txt。

## 调用和存储

Tauri 的 `dispatch` 命令只转发已允许的操作。Rust 启动同目录的 `tracegraph-engine` 子进程，通过标准输入输出交换 UTF-8 JSON 行。每帧包含 `protocol=1`、数字 `request_id`、`method` 和 `params`。回复返回相同编号及 `result` 或错误码 `error`。引擎并行处理，消息可能乱序。原生导入和导出由系统选择器提供路径。引擎不执行日志正文。

桌面端使用系统应用数据目录中的 `dev.flamingoff.tracegraph/cases`。应用不自动删除原件或导出的报告。关闭应用后可备份整个案件目录。新导入在冻结成功后更新 `HEAD`，失败时继续使用上一快照。旧快照的查询可用命令行指定同一个 `--root`、`--case`、`--snapshot`、`--run` 复核。工作台提供历史快照、差异、案件删除、加密备份及选中路径报告。详见[使用手册](WORKBENCH.md)。

## 分层验证

1. 在仓库根目录执行 README 中的三条回归命令。`python tools/smoke_engine.py` 从临时目录多次独立启动程序，验证中文路径、跨案、Parquet 对账、EVTX、证据、规则、GNN、问答、归档恢复、重放和报告。
2. 在 `desktop/src-tauri` 运行 `cargo test --locked`，Rust 测试会关闭并重启同一打包引擎，检查相同调查结果。需要先运行 `python tools/build_engine.py` 和 `npm run build`。
3. 单独的测试环境中安装 Playwright 和 Chromium。在仓库根目录执行 `python desktop/tests/browser_smoke.py`。可设置 `TRACEGRAPH_ENGINE` 为冻结引擎的绝对路径，`TRACEGRAPH_CHROMIUM` 为本机 Chromium 可执行文件。测试使用实际编译出的前端，浏览器替代原生 WebView、命令分发与文件对话框。测试中禁止请求外部资源。
4. 在没有 Python 开发工具的目标机上安装，断网，打开演示，双向查询并切换严格视图。取消一次导入，再正常导入。导出后关闭重开，复核原来的查询编号和证据。另测不同案件间隔离、失败恢复、低磁盘空间以及卸载后用户原件是否保留。只有完成此步骤才具备相应平台的安装验收记录。

## 在临时系统中试装

[桌面构建](../.github/workflows/desktop.yml)使用只读仓库权限，分别在 Apple Silicon、Windows x64 和 Ubuntu x64 上打包，测试构建物保留 14 天。它不会创建提交或发布正式版本。[安装验证](../.github/workflows/install.yml)在另一台全新的临时运行器上下载同一仓库 main 的成功构建。构建结束时只检查该次构建对应的安装包。手动运行时，各平台分别选择 main 最近十次推送构建中最新可用且未过期的安装包。各平台的来源版本可能不同，验证摘要逐一列出真实的提交和构建编号。

macOS 只读挂载磁盘映像，将应用复制到临时目录，弹出映像后再运行。Windows 使用 NSIS 安装到临时目录。Linux 使用 dpkg-deb 解包并在虚拟显示器下启动，不改写系统软件包数据库。两次启动都必须由原生窗口发起同一条合成调查，检查新生成的查询文件、快照编号、结果摘要，并调用安装目录中的引擎重放。期望 10 个事件、9 条边且未截断。脚本只用于一次性运行器，发现原有案件目录会退出。

该检查能发现安装包缺失引擎、窗口启动失败或前后端通信中断。它不能替代断网、无开发环境、发布签名、系统安全提示、原生文件对话框、手工交互和卸载验收。
