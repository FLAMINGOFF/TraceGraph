# 可选的跨设备协作

5.0 的[可选 REST 网关、身份代理与数据库协调](V5OPS.md)使用单独的服务入口。4.0 新增[策略 2、联合身份、硬件确认和独立冷备工具](OPERATIONS.md)。以下说明适用于单协调机模式。

通过单台受信任的协调主机集中保存加密案件，多个客户端可同时检索、回溯、比较状态、写协作笔记和提交独立复核意见。客户端连接时使用双向 TLS，同时验证服务器证书及预先登记的服务器指纹。服务端根据客户端证书指纹限定一个案件、一个成员，并要求该成员的案件口令。每个会话在单独的引擎进程中运行。

此入口只在显式启动 `python -m tracegraph.team_network serve` 时监听。常规桌面工作台和命令行不会自动开放端口。当前远程客户端是独立的 Python 命令行程序。浏览器与桌面端没有远程连接设置。共享范围限于同一台协调主机上的案件，不提供跨节点复制、故障转移或离线合并。

## 使用前

1. 服务端和客户端均使用可信的项目源码和独立 Python 环境。服务端安装 `requirements.txt`。下方所有命令从仓库根目录执行。首次实验先使用文末的合成验证程序。
2. 在协调主机上按[案件管理说明](TEAM.md)创建或迁移受保护案件，为每位成员使用不同代号、独立口令与适当权限。普通案件和演示案不能直接共享。按容量设置受保护的 `TRACEGRAPH_WORKDIR`，隔离系统临时目录和案件目录。用户口令会在 TLS 内传送给受信任的协调主机，由当地引擎验证。服务端管理员、操作系统、存储及日志环境必须可信。
3. 使用授权的独立证书机构签发服务器证书和每人独立的客户端证书。服务端证书的 SAN 须与客户端使用的 DNS 名或 IP 一致，证书用途须匹配服务端或客户端身份。妥善限制本机私钥以及策略文件权限。受信任的 CA 文件、证书、私钥、口令和实际策略不得加入项目仓库。协议使用 Python 标准库 [SSLContext](https://docs.python.org/3.12/library/ssl.html)，要求 TLS 1.3，严格校验双方证书。
4. 在受控内网中使用，预先限制获准接入的主机和端口。默认仅监听 `127.0.0.1`。需要远程协作时显式指定一块已配置的私网 IPv4 地址，支持 `10.0.0.0/8`、`172.16.0.0/12` 和 `192.168.0.0/16`。不支持通配或公网监听。不要将服务暴露在公共网络上。

## 登记证书

以下仅为示例路径。`fingerprint` 读取单张 PEM 叶证书，输出小写十六进制 SHA-256。完整证书链可用于 TLS 服务启动，计算指纹时单独提供叶证书。管理员与成员应通过独立可信渠道确认指纹。

```sh
python3 -m tracegraph.team_network fingerprint /private/identity/server-leaf.pem
python3 -m tracegraph.team_network fingerprint /private/identity/member-leaf.pem
```

管理员在仓库外建立 UTF-8 策略文件，将示例中的占位符替换成客户端实际证书指纹。每个指纹只能出现一次。角色由加密案件的成员表决定，策略文件不能提升成员权限。

```json
{
  "version": 1,
  "members": [
    {"sha256":"<客户端证书的64位小写十六进制指纹>","case_id":"Review","user":"Observer"}
  ]
}
```

## 启动服务与客户端

下面采用回环地址，服务端叶证书需包含对应 IP 的 SAN。若使用内网地址，分别更改服务端 `--bind` 与客户端 `--host`，并核对相应证书的 SAN。

```sh
python3 -m tracegraph.team_network serve \
  --root /private/cases --policy /private/identity/policy.json \
  --ca /private/identity/client-ca.pem --cert /private/identity/server.pem \
  --key /private/identity/server.key --bind 127.0.0.1 --port 9437
```

在客户端的独立终端执行以下命令，将占位符替换成已经核对的服务器指纹。应用只在对方证书和指纹验证成功后通过隐藏输入提示读取案件成员口令。不接受从命令行参数或普通标准输入提供口令。终端无法隐藏输入时会中止登录。

```text
python3 -m tracegraph.team_network connect \
  --host 127.0.0.1 --port 9437 --server-sha256 <服务器指纹> \
  --ca /private/identity/server-ca.pem --cert /private/identity/member.pem \
  --key /private/identity/member.key --case Review --user Observer
```

登录成功后按行输入 JSON，每行一条命令。以下示例使用 [Review 合成案件](TEAM.md)。按 Ctrl+C 结束连接。命令行返回的规范化字段、事件编号和笔记可能含有敏感信息，客户端的终端滚屏和输出重定向也要按案件资料管理。

```jsonl
{"method":"search","params":{"limit":5}}
{"method":"trace","params":{"seed":"e5","max_hops":7}}
{"method":"history","params":{"at":14000000,"compare_at":11000000}}
{"method":"identities","params":{"host":"H1"}}
{"method":"hypotheses","params":{"language":"zh"}}
{"method":"notes","params":{}}
{"method":"review","params":{"event_id":"e2"}}
```

管理员或分析员在对应案件和调查授权范围内可用 `note` 附加笔记，使用 `annotate` 记录独立人工判断。`annotate` 要求 `event_id`、`vote` 和 `reason`，其中 `vote` 为 `normal`、`anomaly` 或 `unknown`。每人只能对同一快照中的同一事件表决一次。首次复核意见对另一复核人隐藏。发生分歧或有一方无法判断时保留未决状态。不要在笔记中提前公开投票。

```jsonl
{"method":"note","params":{"event_id":"e2","text":"请复核此处的文件版本记录"}}
```

## 范围和运行限制

- 只允许 `search`、`timeline`、`history`、`identities`、`hypotheses`、`trace`、`notes`、`note`、`review` 和 `annotate`。不允许选择其他案件、指定文件、访问原始行、管理成员、启动模型、导入、导出或执行任意脚本。普通检索按请求时的当前快照运行。多人独立评审时由管理员暂停追加导入，确保复核同一快照。
- 单个服务进程最多同时处理 4 个连接，包含握手中的连接。每个连接最多 64 条操作，入站每帧最多 16 KiB，出站最多 8 MiB。单次检索至多 250 条，图查询至多 250 个事件、500 条边和 12 跳。需要更大范围时改用本机工作台。
- 握手超时 10 秒，等待下一次读取超时 60 秒，每次引擎调用限 120 秒，会话连接最长 10 分钟。协调主机可能仍在处理已接收的请求。写入遇到超时后，重新连接并核对已有记录，避免重复追加。异常终止后按[加密案件恢复步骤](TEAM.md)检查临时明文及审计状态。
- 更新策略时在同目录写好完整文件再原子替换。可移除某证书指纹，也可在本机从案件中撤销该成员。每次操作前复查指纹绑定，成员身份和权限由本次案件事务复核。变更从下一次访问生效，已经交付的资料不会自动收回。证书到期、更新或撤销时同步管理信任文件与登记指纹，停止旧进程并重新加载证书。
- 此版本没有集中身份服务、外部审计存证、自动证书吊销查询、跨主机容灾或长期连接代理。按需启动，结束后关闭协调服务。不要将样本测试结果视为生产环境认证。

## 独立验收

```sh
python3 -m unittest discover -s tests -p test_team_network.py -v
python3 tools/verify_network.py
```

第一条检查接口白名单、参数、帧边界、策略和监听条件，不启动服务。第二条要求系统提供 OpenSSL 3 命令行程序和回环连接权限。验证脚本在临时目录生成一次性测试身份和合成案件，用随机回环端口连接两个互相隔离的引擎进程，核验笔记、角色权限、独立复核、时间旅行、身份图、假设、成员撤销和策略即时更新。测试不读取真实私钥或实际案件。已在 Linux 本机执行，通过。跨设备连接、实际机构证书和生产负载尚未验证。
