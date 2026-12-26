# TraceGraph 6.0 原生发布与离线安装包回退

`tools/platform_release.py` 默认仅输出构建计划。原生发布、离线清单签名和选择可安装版本是三个独立操作。选择器只操作指定的安装包缓存，不启动安装程序、不替换运行中的桌面程序、不读写案件。操作系统安装与案件兼容性检查仍由部署方完成。

## 检查原生构建计划

在仓库根目录执行。仅打印平台、预期文件名、签名工具以及是否需要在线时间戳或公证。

```sh
python3 tools/platform_release.py native --platform darwin
python3 tools/platform_release.py native --platform win32
python3 tools/platform_release.py native --platform linux
```

| 发布平台 | 构建条件 | 原生验证 |
| --- | --- | --- |
| macOS arm64 | Developer ID Application 身份和已配置的 Apple 公证凭据 | `codesign`、`stapler`、`spctl` 对应用进行核验 |
| Windows x64 | 系统证书存储、`TRACEGRAPH_CERT_THUMBPRINT` 与 HTTPS 时间戳服务 `TRACEGRAPH_TIMESTAMP_URL` | `signtool` 核对安装程序及桌面程序 |
| Linux amd64 | 已配置的本地 GPG 密钥与 `TRACEGRAPH_GPG_FINGERPRINT` | 生成并核对软件包的分离式签名 |

只在具备发布权限且与所选平台匹配的构建机上显式附加 `--sign`。macOS 和 Windows 还需 `--online` 才会进入已有的 `tools/distribute.py` 构建链。对外的公证与时间戳请求需要单独授权。签名链使用已配置的宿主机凭据，禁止将私钥、密码或证书包放进仓库。构建前清空或移走旧产物，由原生工具验证后输出安装包和软件清单的 SHA-256。原生构建仍需准备好锁定的依赖，单靠计划命令无法证明证书可用。

使用 `tools/release_guard.py sbom` 生成 CycloneDX 软件清单。原生签名完成后，按 `tools/release_guard.py sign --help` 为最终安装包生成 `release.json`。该步骤使用发布者的独立签名密钥，密码经交互输入。把对应的公钥和已批准回退版本的 SHA-256 通过受信任的独立渠道交给部署方。禁止仅从待验介质读取信任锚。

## 离线选择与回退

下例使用 Linux 安装包。`CACHE` 指向现有的、仅部署账户可写的专用目录。`PIN` 是固定的十六进制发布公钥。`OLD_FEED` 与 `NEW_FEED` 各含一个规范化的 `release.json` 和它指定的安装包。请保留外部独立的版本清单与可靠时钟。

```sh
python3 tools/platform_release.py enroll --root "$CACHE" --public "$PIN" \
  --platform linux --current 5.0.0 --feed "$OLD_FEED"
python3 tools/platform_release.py advance --root "$CACHE" --public "$PIN" \
  --platform linux --current 5.0.0 --feed "$NEW_FEED"
python3 tools/platform_release.py status --root "$CACHE" --public "$PIN" --platform linux
```

1. `enroll` 仅接受初次登记，要求签名清单版本与所报的当前版本完全一致。工具不会自行探测系统安装状态。
2. `advance` 对照当前选中版本并复验其安装包。新版本必须高于此缓存记录的历史最高版本。先对新安装包验证签名、有效期、目标平台、文件大小和内容摘要，再保留前一个版本作为唯一回退项。
3. `status` 重新核对当前选中的安装包，返回 `active`、`previous` 和 `high`。缓存中的路径由 `package-` 加 `active.manifest` 指定目录，文件名按版本和平台生成。例如 Linux 6.0.0 为 `TraceGraph_6.0.0_amd64.deb`。真正安装前单独核验原生签名、备份案件并在隔离环境测试兼容性。Linux 的 `.asc` 分离签名由部署方另行保存。
4. 若确需回退，用受信任记录中的 `OLD_SHA256` 精确指定前一个安装包。工具只接受已登记的直接上一版，并重新验证该包。回退后清除回退项，同时保留最高版本。因此旧更新源无法再次推进至先前已接受的版本。

```sh
python3 tools/platform_release.py rollback --root "$CACHE" --public "$PIN" \
  --platform linux --current 6.0.0 --previous 5.0.0 --digest "$OLD_SHA256"
```

## 故障边界

- 过期、被替换、损坏或跨平台的回退包会被拒绝。应在更新前确认两份清单的剩余有效期。若已选版本过期或缓存损坏，在新建的专用目录中使用经批准的当前版本和有效清单重新登记。保留旧目录供核查，并用外部版本记录检查最高版本。
- 选择器使用单写入者目录锁 `.writer` 和同一文件系统中的原子指针替换。意外中断后先确认没有其他写入进程，再由管理员检查残留锁和未引用的安装包。历史安装包不会自动删除。校验可能需要额外一份安装包的临时空间。
- `selected.json` 是受本机目录权限保护的本地状态。可任意改写或还原整个缓存的账户也能更改最高版本记录。该设计依赖部署方保存的外部版本和摘要记录。安装包签名不会证明本地缓存未被整体复原。
- `python3 -m unittest discover -s tests -p 'test_v6release.py' -v` 使用临时测试密钥和无执行能力的字节串，覆盖过期、摘要错误、平台不符、指针替换中断、锁冲突和回退后重放。原生签名路径由模拟进程测试，真实证书、在线公证和跨平台安装需另外验收。
