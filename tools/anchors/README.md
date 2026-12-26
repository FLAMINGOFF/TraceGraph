# 为 TraceGraph 证据回执追加硬件签名

在可信离线主机的项目根目录操作。使用安装了 PyNaCl 的 Python 3.11+ 环境和系统 OpenSSL。工具先核验 TraceGraph 原有签名、证据目录全部文件和已公布的回执摘要，再由指定硬件给摘要追加第二份签名。签名、公钥和密钥引用都须保存在证据包外。请使用本地私有目录和不可变的证据副本，避免运行中更换文件。

## 固定核验依据

保管人从 TraceGraph `sign` 的成功结果中保存 `fingerprint` 和 `receipt`。前者是原签名人的 Ed25519 公钥指纹，后者是原始 proof.json 字节的 SHA-256。通过独立可信的登记簿发布这两项以及下文登记的第二把公钥指纹。三者都使用小写 64 位十六进制。登记簿须对访问者鉴权，对变更留痕。请避免将敏感案件标识公开发布。

下列命令在同一个 shell 中执行。先将 `PACKAGE` 设为签名证据包目录，`SAFE` 设为已存在的私有工作目录，将 `SIGNER` 和 `RECEIPT` 设为可信登记值。选择一个硬件分支。公钥登记只做一次。核对硬件来源后将显示的指纹登记，把批准的登记值设为 `PIN`。核验时不得临时信任随包送达的指纹。

```sh
umask 077
tg_anchor() { python3 -I tools/anchors/anchor.py "$@"; }
```

### Linux TPM 2.0

要求本机 /dev/tpmrm0、/usr/bin 下的 tpm2-tools 和已由管理员配置的持久化 RSA 签名密钥。将 `HANDLE` 设为管理员确认的十六进制持久句柄。只支持可按现有本地授权直接使用的非受限 RSASSA/SHA-256 签名密钥。本工具没有配置或清空 TPM 的命令。需要额外口令、策略会话或受限签名票据的环境不适用。参考 [tpm2_readpublic](https://tpm2-tools.readthedocs.io/en/latest/man/tpm2_readpublic.1/) 和 [tpm2_sign](https://tpm2-tools.readthedocs.io/en/latest/man/tpm2_sign.1/)。

```sh
tg_anchor tpm-public --handle "$HANDLE" --public "$SAFE/public.der"
```

完成登记后签名。工具在签名前核对持久句柄对应的公钥指纹，签完再用该公钥离线验签。

```sh
tg_anchor tpm --handle "$HANDLE" --pin "$PIN" --package "$PACKAGE" \
  --signer "$SIGNER" --receipt "$RECEIPT" --signature "$SAFE/receipt.sig"
```

### macOS Secure Enclave

要求 macOS 11 以上、可用的 Secure Enclave 及 Apple 命令行开发工具。[CryptoKit](https://developer.apple.com/documentation/cryptokit/secureenclave/p256/signing/privatekey) 生成 P-256 签名密钥。仅在已解锁的原设备上使用该密钥。设备绑定的引用文件仍需严格保密，策略没有要求每次用户在场。请勿将其作为普通私钥备份或随证据分发。

```sh
/usr/bin/swift tools/anchors/Enclave.swift create "$SAFE/device.ref" "$SAFE/public.der"
```

完成登记后通过主工具签名。Swift 的 sign 分支供主程序内部调用，证据包验证由 Python 执行。

```sh
tg_anchor enclave --key "$SAFE/device.ref" --public "$SAFE/public.der" --pin "$PIN" \
  --package "$PACKAGE" --signer "$SIGNER" --receipt "$RECEIPT" --signature "$SAFE/receipt.sig"
```

## 独立离线核验

核验人只需证据包、签名、公钥和三个已登记值。主工具不会连接网络，验签不需要原设备。

```sh
tg_anchor verify --public "$SAFE/public.der" --pin "$PIN" --package "$PACKAGE" \
  --signer "$SIGNER" --receipt "$RECEIPT" --signature "$SAFE/receipt.sig"
```

公钥指纹以 DER SubjectPublicKeyInfo 的 SHA-256 计算。第二签名覆盖 ASCII 字节 `TraceGraph custody receipt v1\n`、回执的 64 个小写十六进制字符和最后一个 LF。RSA 保存原始 PKCS#1 v1.5 签名，P-256 保存 DER ECDSA 签名，二者都使用 SHA-256。输出文件必须新建，签名校验成功才写入。原签名和登记值不匹配、硬件缺失或系统工具出错均返回非零状态。没有软件签名回退。

有效签名只能关联到固定公钥。登记环节仍需独立确认密钥驻留、设备来源、权限和操作人员身份。这里不包含硬件远程证明、可信授时或日志防回滚。签名前还须评估采集记录及原件是否完整。

```sh
python3 tools/anchors/test_anchor.py -v
swiftc -typecheck tools/anchors/Enclave.swift
```

第一条命令仅生成一次性软件测试向量，覆盖两种离线签名及篡改拒绝。第二条仅用于 macOS 类型检查。硬件验收需在真实设备执行登记、签名和异机核验，再用错误指纹复测拒绝。
