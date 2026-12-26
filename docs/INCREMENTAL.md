# 加密检查点的增量存储

已有 `tracegraph.resilience backup` 生成的检查点时，可将归档和策略库按 1 MiB 分块存入独立仓库。每个块以 SHA-256 标识。每一代都有完整的块列表和原始清单，恢复时无需按时间重放之前的代。请在备份卷之外保管原始 `receipt`，并独立核对案件和期望的代次。仅凭仓库中的文件名无法识别旧版本回退。

## 保存和演练

以下示例从 `/mnt/checkpoints/$RECEIPT` 读取 Lab 的既有检查点。先将 `RECEIPT` 设为已独立保存的 64 位小写十六进制摘要。分块仓库和输入或输出卷须预先创建、互不嵌套，使用访问受限且支持硬链接的本地文件系统。演练目录 `/srv/tracegraph-drill` 须尚不存在。

```sh
python -m tracegraph.incremental pack --case Lab \
  --volume /mnt/checkpoints --repo /mnt/chunks --receipt "$RECEIPT"

python -m tracegraph.incremental materialize --case Lab \
  --volume /mnt/restore --repo /mnt/chunks --receipt "$RECEIPT"

python -m tracegraph.resilience drill --case Lab --admin Owner \
  --root /srv/tracegraph-drill --volume /mnt/restore --receipt "$RECEIPT"
```

前两步无需口令或明文密钥，不解密案件。`materialize` 核对原清单、块摘要和按顺序重组的文件摘要，在输出卷生成 `$RECEIPT` 子目录。`verified` 只表示检查点字节通过核验。第三步由原恢复程序交互询问管理员口令、验证身份、打开归档并核对案件，演练不会发布新案件。

## 复用和边界

- `added` 和 `added_bytes` 记录本次新增的块数与字节数。`reused` 和 `reused_bytes` 按已核验的引用次数计数，包含同代重复块。统计不含索引和文件系统开销。重新保存完全相同的检查点通常新增零块。
- 仅策略日志变化时，未改写的密文归档可完整复用。案件重封使用随机化加密，即使只有少量明文变化，密文也可能全部改变。分块存储无法保证跨代节省空间，每次仍要读取和校验完整检查点。
- 策略库含成员元数据和封装信息，索引可见案件标识、块相等性和大致大小。请隔离不同授权范围的仓库，避免向其他人开放文件写权限。不要删除仍被其他代引用的块，另行保留独立副本。
- 每代最多 143360 个块，索引上限 12 MiB。保存先同步块再发布索引，恢复先写临时副本并验证，再独占新目录，最后发布清单。目录同步在 POSIX 上执行。已有文件始终保留，目标子目录即使为空也拒绝覆盖。
- 中断后可能残留无索引的块或缺少清单的目标目录。前者可在下次保存时重新验证复用，后者应改用新的恢复卷重试。遇到损坏时请使用独立副本，工具不会覆盖可疑对象。

## 回归

运行 `python -m unittest discover -s tests -p test_v5_backup.py -v`。测试覆盖跨代复用、错误案件或回执、替换有效块、内容损坏、符号链接、同步失败和防覆盖。安装 PyNaCl 后还会创建真实加密案件，在仅策略变化后验证密文归档复用并完成管理员恢复演练。

一次本地 CLI 演练使用仓库的合成样例 `fixtures/01_backward/events.jsonl`，关闭 Parquet 写入。首次保存新增两块，共 132995 字节。解锁后重新上锁，再次保存新增一块策略库，共 20480 字节，并复用 112515 字节的归档。重建第二代后管理员演练通过。具体字节数会随环境和数据变化。
