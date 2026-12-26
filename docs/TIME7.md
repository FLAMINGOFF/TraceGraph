# 双时间轴与结论复核

在桌面运行一次溯源，按 `Alt+C`。底部的「证据可见时间」选择已发布批次，「调查时间机」选择事件截止时刻。换批次时重置到该批第一页的末帧，重新选择相同事件时刻即可对照。A、B 双帧对比用于同一批次内的两个事件时刻。问答限于 B 页截至当前帧的完整观测。切换帧时清空旧回答。点击引文在帧内定位。回到固定快照后才可跳转主窗口查看完整调查。

## 复现一条迟到写入

以下命令在仓库根目录运行，只创建临时合成案件。首次入库时观测到一条完整替换和一次读取。补录的第二次替换改变了读取所对应的版本。原有两条原始观测仍可核验。时钟值为 UTC 微秒。

```sh
python3 - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
import json
from tracegraph import service
from tracegraph.adapters import event_id

with TemporaryDirectory() as folder:
    root = Path(folder) / "cases"
    path = Path(folder) / "records.jsonl"
    def publish(rows):
        with path.open("w", encoding="utf-8") as f:
            for key, t, op in rows:
                row = dict(id=key, t=t, op=op, host="H", actor=key, object="F")
                f.write(json.dumps(row) + "\n")
        service.dispatch(root, "import", dict(case_id="Trial", sources=[("replay", path)], parquet=False))
        run = service.dispatch(root, "trace", dict(case_id="Trial", seed=event_id("replay", "H", "read")))
        return lambda action, **p: service.dispatch(root, "v7", dict(case_id="Trial", section="time",
            run_id=run["run_id"], snapshot_id=run["snapshot_id"], action=action, **p))
    old = publish([("v1", 1, "replace"), ("read", 3, "read")])
    receipt = old("frame")["clock"]["seq"]
    baseline = old("save")
    now = publish([("v2", 2, "replace")])
    print("then", now("frame", receipt=receipt, at=3000000)["links"])
    print("now", now("frame", at=3000000)["links"])
    check = now("history", revision=baseline["id"])
    print("affected", check["affected"])
    assert check["affected"] == 1
PY
```

可在两次发布后打开当前快照运行溯源，切换「证据可见时间」查看旧批次。若希望用桌面复核，请在私有案件路径执行等价的两次导入。上面的临时目录在脚本退出时自动清理。

## 保存与修订

- 选择「结论复核」，点击「保存独立基线」。先记录本页已展示观测之间的关系，再记录观测本身，最多 128 项。保存每项的规则编号、引用、归一化内容与原件坐标的联合摘要。进程顺序关系始终标为候选，只有这些结构化断言参与自动复核。路径可达不能证明文件内容、行为意图或人员身份。
- 在当前案件的最新快照打开指挥中心，默认自动重算最近一份匹配基线，并在「结论复核」显示受影响数量。其他版本可下拉选择。起始时间和严格模式须一致，播放截止时间须覆盖原基线。原始事件截止时间维持不变，防止拿后续活动误判当时结论。复核按案件和时间窗进行，允许新的查询起点。
- 缺失记录、失去依据的关系、发生变化的规则或证据均交回人工判断。可先核查引文，再输入理由，确认批量撤回本次受影响项，生成仅保留仍有支持的修订版。系统不会自动宣布新解释成立。要记录新假设下的图关系，请另存独立基线。若其他人同时修订，请刷新后重查。
- 历史版本保留原创建时间、复核人、理由、前版标识和版本链。遮盖模式隐藏人名及理由。普通案件使用本地操作者标记，保护案件使用当前成员。查看者无法写基线。基线列出保存前同快照同查询最多 32 个已有签名包回执，原导出包独立保管。修订版为案件内带摘要的结构化记录，不继承原签名。链头应另行保管，本地摘要链无法单独防止整个目录被替换或回滚。

## 时间边界与限制

- 证据可见时间取本机审计链中导入、轮询发布、演示创建、保护或恢复时的快照记录。按发布批次区分。没有传感器收件时间时不会推算。没有完整发布记录的旧快照只能固定查看。批次时间来自本机毫秒时钟，展示按毫秒截取，按时刻选择时保守使用该毫秒末尾。时钟倒退时须改用序号。桌面列出最近 256 次发布。审计链不一致时停止。
- 事件须完整落在查询窗口内，并满足 `hi <= at`。以完成时间和编号分页，每页至多 1,000 条。图重建覆盖窗口内截至该帧的完整观测、冲突写入和映射，随后只展示本页关系。不会沿用完整调查的边、结论或处理状态。当前窗口可能包含原始溯源路径外的观测。严格模式排除进程候选边。切帧时异步重建，计算期间暂停展示边和状态，不复用其他帧的推断。
- 每张表预算 20,000 行，投影文本合计不超过 1,600 万字符，单页上限 200 万字符。超出投影预算时只返回观测与独立规则命中，须缩小窗口后再做关系复核、状态核验或问答。轨道与三维显示仍沿用[桌面预算](V6DESK.md)。分组缺失不能证明行为未发生。
- 单页问答不扩展至其他页、历史对话或外部模型。依据原始材料复查引用。图和问答针对所选快照的归一化结果。原件冲突可能已由该版解析器隔离，无法从隔离后结果逆推出被拒绝行的内容。若要查看冲突出现前的可见证据，请使用更早的发布批次。
- 命令行使用 `python3 -m tracegraph v7 --case CASE --run RUN --section time --action frame --options options.json`。参数文件可用 `{"at":3000000,"receipt":1,"masked":true}`，也可用 `as_of_us` 代替 `receipt`。不指定证据时钟使用固定快照，不指定事件时钟使用本页末帧。比较使用 `compare` 和 `compare_at`，问答在 `frame` 参数中附加 `question`。复核接口依次为 `save`、`history` 和 `review`，修订时提交选中版本的 `revision`、最新 `head`、按原顺序列出的全部受影响断言编号 `affected` 和 `reason`。请将时间、理由和导出保存在经授权的环境内。

运行 `python3 -m unittest discover -s tests -p test_time7.py -v` 复核时间边界、同实例后续冲突、迟到补录、原件变化、版本历史和并发拒绝。
