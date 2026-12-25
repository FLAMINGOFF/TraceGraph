# 唯一贡献者的验证流程

目标账户为 **FLAMINGOFF**。提交名称、提交邮箱、当前登录身份和 GitHub 实际归属需要分别检查。这里的命令不授予提交或推送权限。

## 确定仓库和身份

1. 使用已有 [FLAMINGOFF/TraceGraph](https://github.com/FLAMINGOFF/TraceGraph) 的 main 分支。保留 README.md、LICENSE 和初始提交。仅对 [原始提交 430ee52](https://github.com/FLAMINGOFF/TraceGraph/commit/430ee52f94e4a65020ae8ca9aa9a0f9cfa435b0e) 保留 GitHub 记录的作者 FLAMINGOFF 和网页端提交者 web-flow。该例外按完整 SHA 固定，必须是唯一根提交，不适用于后续提交。对已经存在的仓库，检查默认分支及待发布分支是否已有其他贡献者。若存在其他作者，保留历史并报告，不要导入这些提交再改名。
2. 在当前开发环境通过可信 GitHub 账号界面核对登录名和目标远端。若已安装 GitHub CLI 且已获准联网，可用 `gh api user --jq .login` 核对 CLI 当前登录名。CLI 身份不代表其他 Git 传输工具使用同一账户，仍需核对实际推送环境。
3. 通过已授权的账号信息或 [GitHub 邮箱设置](https://github.com/settings/emails) 确认绑定的提交邮箱，优先该账户已确认的 noreply 地址。不要将个人私有邮箱公开写入 Git 历史。无法核实时保留本地成果。不根据用户名、数字 ID 或示例地址猜测。使用本地会话变量 `FLAMINGOFF_COMMIT_EMAIL` 指定这一个经过核对的地址。变量不是证明，不将它写入仓库或输出日志。
4. 仅在本人已授权配置此项目时设置仓库级 Git 身份。不要覆盖全局设置，不要替其他账号构造身份。检查是否有宿主平台、钩子、环境变量或自动化工具会另加作者。存在无法控制的署名附加行为时，仅交付本地改动或补丁。

## 只读检查命令

```bash
python3 -B tools/test_identity.py
python3 tools/check_identity.py preflight --message-file MESSAGE.txt
python3 tools/check_identity.py history
```

- `MESSAGE.txt` 代表实际待提交的 UTF-8 消息文件，应用真实路径替换，放在项目外。预检核对 `git var GIT_AUTHOR_IDENT` 和 `git var GIT_COMMITTER_IDENT` 的实际值及消息。没有 `--message-file` 只能做初步身份核对。
- 已有历史时，先在完整可信的本地目标历史和拟发布版本分别运行 `history`。推送前在完整本地历史中确认最新 origin/main 仍是待发布 HEAD 的祖先。禁止强推。每次产生提交后立即跑历史检查。不要先发布再检查。
- `history` 只读取当前 HEAD 可达的原始提交对象及所有父链。它校验固定的唯一根提交，拒绝空历史、浅克隆、不完整读取、新提交邮箱或姓名不符、共同署名标记和超过 16 MiB 的提交。所有检查必须返回 0。它不覆盖其他分支、远端未同步历史及之后添加的元数据。
- 任何一步未通过，暂停提交或推送，并说明原因。不要伪造、删除或覆盖历史。本地实现及测试仍可继续。
- 获授权推送后，复核远端目标提交 SHA、GitHub 上作者和提交者对应账号、最终提交信息及默认分支贡献者。贡献者列表可能晚于提交更新。存在不同账号、未关联账号或待同步时分别记录，不作保证。禁止以平台自动合并来跳过复核。

## 适用边界

本地脚本无法约束远端自动化、其他分支、后续 GitHub 操作或他人向仓库写入。需要在仓库权限允许的范围内维持唯一写入者策略。身份检测不会改写 Git 配置、安装钩子、代为授权或推送。仓库保留第三方许可证及合法署名。

## 参考

- [Git 对有效身份的说明](https://git-scm.com/docs/git-var)
- [GitHub 提交邮箱与账户关联](https://docs.github.com/en/account-and-profile/concepts/email-addresses)
- [GitHub noreply 地址格式](https://docs.github.com/en/account-and-profile/reference/email-addresses-reference)
- [GitHub 共同署名](https://docs.github.com/en/pull-requests/how-tos/commit-changes/creating-a-commit-with-multiple-authors)
- [GitHub 贡献者统计范围](https://docs.github.com/en/repositories/viewing-activity-and-data-for-your-repository/viewing-a-projects-contributors)
