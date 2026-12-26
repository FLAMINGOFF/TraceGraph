# 研究数据的字段投影和计数预算

这套独立命令供受信任的本地数据保管员处理已获授权的离线 JSONL。原件、桌面案件库和重放引擎都不受命令修改。只向研究者提供经批准的计数结果。角色明细、密钥、台账和原件均不能交给只获准查看统计结果的人。

## 试运行

以下 POSIX shell 示例只在新建的临时私有目录产生合成数据。依赖由根目录 requirements.txt 锁定。示例把不同角色放在一起便于验证，实际运行应把签名密钥和每个接收者的私钥分别保管在受控卷中。密钥文件未加口令。先通过独立可信渠道核对各方公钥，再填入授权和验签参数。不要将私钥内容放在参数、环境变量或仓库里。

```sh
set -eu
umask 077
work=$(mktemp -d)
db="$work/derivatives.db"
owner="$work/owner.key"
reader="$work/review.key"
source="$work/research.jsonl"
printf '%s\n' '{"kind":"file","host":"test-a"}' '{"kind":"process","host":"test-b"}' > "$source"

tg_privacy() { python3 -m tracegraph.privacy "$@"; }
tg_property() { python3 -c 'import json,sys; print(json.load(sys.stdin)[sys.argv[1]])' "$1"; }

trusted=$(tg_privacy keygen --kind owner --key "$owner" | tg_property public)
review=$(tg_privacy keygen --kind reader --key "$reader" | tg_property public)
tg_privacy init --db "$db" --owner "$owner" --budget 1000
projection=$(tg_privacy seal --db "$db" --owner "$owner" --source "$source" \
  --grant review "$review" kind --ttl-hours 24 | tg_property id)
tg_privacy reveal --db "$db" --trust "$trusted" --reader "$reader" \
  --id "$projection" --role review --out "$work/review.jsonl"
tg_privacy count --db "$db" --owner "$owner" --source "$source" \
  --field kind --value file --milli 200
tg_privacy erase --db "$db" --owner "$owner" --id "$projection"
tg_privacy purge --db "$db" --owner "$owner"
python3 -m unittest discover -s tests -p test_v5privacy.py -v
```

计数带随机噪声，每次运行可能不同。示例只支出 200 毫单位，清理后仍余 800。明细导出应只有两条 kind 记录。试验完成后按本地规则处理临时目录，台账清理不会清理导出的明文。

## 授权和到期

- 在受信任且不受其他进程改写的目录操作。POSIX 下台账、私钥和输出文件使用 0600，目录使用 0700。Windows 需要管理员另行配置访问控制。台账初始化、生成密钥、导出明细都要求目标不存在。
- 输入是最多 8 MiB 的 UTF-8 JSONL，每行一个对象，重复键会报错。投影最多 20,000 条记录、40,000 个密文单元，待加密标量合计最多 8 MiB。每个 `--grant 角色 公钥 列表` 只选逗号分隔的顶层标量字段，点号按字面匹配。可重复指定最多 16 个角色，每个角色使用独立公钥，最多 64 个字段。投影保留输入顺序，缺少已授权字段的行输出空对象，显式 null 值原样保留。
- 每个单元分别使用接收者的 [PyNaCl SealedBox](https://pynacl.readthedocs.io/en/latest/public/#nacl-public-sealedbox) 加密。保管员通过 [Ed25519 签名](https://pynacl.readthedocs.io/en/latest/signing/)将密文、行列位置、授权规则、投影编号和截止时间绑定。读取时先用外部固定的公钥核验，再匹配角色和接收者密钥。角色名、字段名、接收公钥、行数、缺项和密文长度仍可见。普通字段中也可能含敏感内容，授权前需审阅。
- 有效期由保管员指定 1 至 8,760 小时。按受信任本机时钟，截止时拒绝导出。定期由保管员运行 `purge` 清理过期投影，或用 `erase` 提前删除指定投影。清理只删除台账内的投影行，不会遍历文件系统。已有副本、备份、快照、导出文件以及设备物理页均不在清理范围。持有密文副本和匹配私钥的人仍可自行解密。需要撤销后续访问时重新签发新投影并更换接收密钥。

## 事件级差分隐私计数

用公开定义的顶层字符串分类执行相等判断。仅向外发布成功的计数结果。相邻数据集定义为增删一行合法记录，计数敏感度至多 1。一个人可能关联多行，不能由此推出个人级保护。多次发布同一群体的数据，包括来源改名、时间窗重叠和两个来源共享记录，都应由同一保管员使用同一个台账。

单次费用 m 是 10 到 1,000 之间的整数，按 ε = m / 1,000 记账。取 q = 1,000 / (1,000 + m)。独立采样两个从零开始、尾概率为 q 的 k 次方的几何随机变量，将它们之差加在真实计数上。噪声在整数 z 上的概率正比于 q 的 |z| 次方。相邻计数的同一输出概率比至多 1 / q，对数为 ln(1 + ε) ≤ ε。最后把负数截到零，这会使小计数存在正偏差。实现使用整数随机抽样，不依赖浮点逆分布。机制背景可参考 [OpenDP 离散噪声说明](https://docs.opendp.org/en/stable/api/user-guide/measurements/additive-noise-mechanisms.html) 和 [NIST SP 800-226](https://doi.org/10.6028/NIST.SP.800-226)。

总预算在初始化时设置为 10 至 10,000 毫单位。每次计数持有 SQLite 写事务检查余额并扣费，提交成功后才返回结果。总额按各次费用相加，删除投影不退费。台账没有跨副本同步或防回滚机制。保管员不能重置、复制、回滚台账后继续对同一群体发布结果。应单独保存累计发布记录，恢复备份时先核算历史费用。该模型假设数据已经过可信验证、提交条件公开，原文、错误、处理耗时和运行环境均不对外暴露。命令行参数只填写公开分类，避免在进程列表或历史记录中泄露敏感值。实现尚未经过独立隐私审计。
