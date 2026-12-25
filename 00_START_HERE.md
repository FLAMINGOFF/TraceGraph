# TraceGraph 开发交接

本包面向 Codex，包含项目设计、第一阶段验收协议、14 组独立合成样例和只读身份检查工具。没有应用程序、真实数据、账号凭证或 Git 历史。

## 使用方式

使用现有的 [FLAMINGOFF/TraceGraph](https://github.com/FLAMINGOFF/TraceGraph) 仓库及 main 分支。将解压后的 TraceGraph 目录交给 Codex，或在本地克隆后把目录里的项目文件合入仓库根目录。保留 .git、现有 README.md、LICENSE、已有代码和本地未提交改动。不要将开发包作为嵌套仓库。若旧版交接包已存在，先比较差异、合并用户改动，采用 v1.1 的连续开发约定。

以下提示词包含开发结束后有条件地提交和推送到 main 的授权。仅做本地开发时，把最后一段中的 Git 写操作授权替换为“仅在本地完成全部开发和测试，不提交、不推送”。

## 直接发给 Codex

> 在我现有的 FLAMINGOFF/TraceGraph 仓库 main 分支继续开发。先合入我提供的 TraceGraph v1.1 交接材料，保留 README、LICENSE、历史及已有改动。通读 AGENTS.md、TASKS.md、PROGRESS.md、docs/DESIGN.md、docs/REPLAY.md、docs/GITHUB.md。一次连续实现 M1 至 M5 并执行最终集成回归，覆盖旧版对首轮范围的限制。直接修改代码并运行测试，不要只给计划。
>
> 每阶段落实实际功能，测试、修复、回归、记录进度后直接进入下一阶段，不询问是否继续。常规方案自行决定。缺少真实 OpTC、系统平台、签名条件、网络或 Git 权限时只标记具体受阻项，继续其他工作，最后重试。用合成样例验证可测部分，禁止虚报真实数据和跨平台结果。每次更新 PROGRESS.md 都写明下一步，恢复会话时核对后续做。
>
> 我授权仅在目标、身份、测试和快进条件核对通过后，将本次合格改动正常提交并推送到 FLAMINGOFF/TraceGraph 的 main。唯一 GitHub Contributor 是 FLAMINGOFF。保留已核对的初始提交，所有新提交的 Author 和 Committer 均为 FLAMINGOFF 并使用同一已核实的关联邮箱。按 docs/GITHUB.md 做预检和历史复核。禁止共同署名、机器人提交、强推和改写历史。无法保证时不发布，继续开发并保留可交付的本地成果。最后用中文一次汇总五阶段状态、运行方法、实测结果、构建物路径、未测项和真实推送状态。

## 先确认交接包

在解压根目录使用 Python 3.11 或更新版本。Windows 可将 `python3` 替换为对应的 Python 启动命令。

```bash
python3 tools/verify_replay.py --fixtures-only
python3 -B tools/test_identity.py
```

两条命令均可在无 Git 仓库、无真实日志的环境运行。第一条只检查样例完整性，第二条模拟提交元数据。两项都不表示回放引擎已经完成。

## M1 结束及最终回归时执行

```bash
python3 -m unittest discover -s tests -v
python3 tools/verify_replay.py
python3 -m tracegraph replay --input fixtures/01_backward/events.jsonl --query fixtures/01_backward/query.json
```

期望从 e5 反查得到 e1、e2、e5。e1 至 e2 是版本关系，e2 至 e5 是同进程内的候选关系。不能据此认定 G 的内容来自 F。

## 目录

- [AGENTS.md](AGENTS.md) 规定执行范围、测试和 GitHub 署名规则。
- [PROGRESS.md](PROGRESS.md) 保存测试证据及下一步，便于中断续做。
- [TASKS.md](TASKS.md) 列出 M1 至 M5 的任务和完成条件。
- [docs/DESIGN.md](docs/DESIGN.md) 是与 Word 和 PDF 同源的设计正文。
- [docs/REPLAY.md](docs/REPLAY.md) 定义 M1 的命令行格式、排序、窗口边界及异常处理。
- [docs/GITHUB.md](docs/GITHUB.md) 说明如何在获授权后检查唯一贡献者。
- `fixtures/` 的每个子目录有输入、查询、预期输出三份文件。
- `tools/` 下的检查器不修改 Git 设置，不发送网络请求，也不执行提交。
