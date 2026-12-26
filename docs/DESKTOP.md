# TraceGraph 桌面端构建与复核

版本 5.0.0。按目标系统分别构建。源码开发需要 Python 3.12、Node.js 22、npm、稳定版 Rust 和 [Tauri 2 本机编译依赖](https://v2.tauri.app/start/prerequisites/)。安装包内置引擎，运行时使用本机 WebView。开发时下载依赖需要网络。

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

## 旧案和混合来源复核

在仓库根目录使用安装了 requirements.txt 的 Python。第一个参数为本机桌面安装目录内的引擎。只使用可信的本地二进制文件和源码。可选的 `--legacy` 会在指定目录执行 0.1 或 1.0 版命令行。可使用 [ee23750](https://github.com/FLAMINGOFF/TraceGraph/tree/ee237503ac8e548dddede728853c6bb644bbad44) 的完整源码副本。

```text
python3 tools/verify_upgrade.py <引擎路径>
python3 tools/verify_upgrade.py <引擎路径> --legacy <旧版源码根目录>
```

第一项在新的临时目录里导入九种合成来源，检查九条证据、PCAP 详情、精简报告、加密还原、列存对账和原查询重放。第二项另用旧版建立演示案及五行测试案，确保旧版查询可以原样重放。将测试案时钟调整两秒，核对五条变更且无新增和删除。随后把两个版本的快照一起加密、还原，再重放旧查询。Linux 下冻结引擎子进程的 PATH 指向空路径。宿主本身仍安装了开发工具。

## 发布状态

此工作流只生成验收构建。Git 提交归属、安装包哈希、平台签名与公证是不同的检查。仓库内没有配置开发者证书、私钥或自动发布。核对下载文件时，在 macOS 使用 `shasum -a 256 文件路径`，Linux 使用 `sha256sum 文件路径`，Windows PowerShell 使用 `Get-FileHash -Algorithm SHA256 -LiteralPath 文件路径`。与[验收记录](../PROGRESS.md)中对应平台的安装文件摘要比对。Actions 下载的 ZIP 外层另有摘要，应先解压再比对。

正式分发前需在授权环境使用发布者证书重新构建并验证安装程序和内置可执行文件，完成 Apple 公证。重新签名后需重新记录文件摘要并复测。请保留系统安全检查。如果系统无法验证发布者，当前版本可在受信任的开发环境中从源码构建。未完成的检查列在 [TASKS.md](../TASKS.md)。

## 单独进行发布者签名

默认构建及 Actions 只生成测试包。签名由已配置的可信本地发行机执行，需自行具有相应证书或密钥使用权。按上文构建并测试引擎、安装前端依赖，移走旧的同类安装包后，在仓库根目录运行 `python tools/distribute.py --sign`。工具不上传发行版本。缺少配置、验证失败或产物不唯一时退出。已验证三平台在缺少相应配置时拒绝执行。本次 Linux 环境不允许 GnuPG 代理创建本地套接字，未能使用临时测试密钥联测签名。未在真实发行身份下执行任一平台的签名。

- macOS 按 [Tauri 签名指引](https://v2.tauri.app/distribute/sign/macos/)配置钥匙串和 APPLE_SIGNING_IDENTITY。使用 APPLE_ID、APPLE_PASSWORD、APPLE_TEAM_ID 或 APPLE_API_KEY、APPLE_API_KEY_PATH、APPLE_API_ISSUER 供公证使用。构建后校验应用签名、公证票据和系统评估。公证需要向 Apple 提交软件。另行在干净设备验证 DMG。
- Windows 按 [Tauri 签名指引](https://v2.tauri.app/distribute/sign/windows/)准备证书存储和签名工具。配置 TRACEGRAPH_CERT_THUMBPRINT 和 TRACEGRAPH_TIMESTAMP_URL 指向受信任证书及 HTTPS 时间戳服务。使用 SignTool 验证生成的 NSIS 安装包与主程序。
- Linux 通过 TRACEGRAPH_GPG_FINGERPRINT 指定 GnuPG 完整指纹，生成并验证 DEB 旁的独立签名。接收端另行确认公钥指纹。
- 不要把证书、口令、密钥、签名服务配置或个人信息存入仓库。核对签名者和嵌入组件后再进行发行审批。报告签名不能代替应用签名。

## Apple Silicon 兼容性复测

默认的安装验收跟随最新 macOS 运行机。另一个独立任务在 macOS 15 的 ARM64 主机上检查指定安装包。只有手动启动或更新兼容性工作流、固定记录时才会运行。使用已经成功的同仓库 main 分支 desktop.yml 构建，保留构建号、完整提交和解压后 DMG 的 SHA-256 在 [apple-silicon.json](../verification/apple-silicon.json)。下载后先核对系统、架构和文件摘要，随后再挂载镜像、复制应用、连续启动两次并回放查询。旧构建产物到期后，应使用新的成功构建和已独立核对的文件摘要更新记录。
