"""Export only numeric spool metrics to an auto-refreshing local HTML file."""
import argparse
from collections import deque
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracegraph.stream import read_status, require  # noqa: E402


def sample(folder, capacity):
    path = folder/"stream.sqlite"
    require(not folder.is_symlink() and path.is_file() and not path.is_symlink())
    if os.name == "posix":
        require(not folder.stat().st_mode & 0o077, "PRIVATE_DIRECTORY_REQUIRED")
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        db.executescript("PRAGMA trusted_schema=OFF; PRAGMA query_only=ON; BEGIN;")
        late = json.loads(db.execute("SELECT value FROM profile WHERE id=1").fetchone()[0])[-1]
        status = read_status(db, capacity, late)
    status["partitions"] = len(status["partitions"])
    require(all(type(v) in (int, float, bool) or v is None for v in status.values()))
    return status


def page(s, rates, interval):
    updated = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    refresh = f'<meta http-equiv="refresh" content="{interval}">' if interval else ""
    cards = (("接收", s["received"]), ("发布", s["published"]), ("待发布", s["pending"]),
             ("候选关系", s["candidate_links"]), ("迟到", s["late_total"]),
             ("重复投递", s["duplicates_total"]), ("重排主体", s["reindexed_scopes"]),
             ("恢复发布", s["resumed"]))
    cells = "".join(f"<div>{label}<strong>{value:,}</strong></div>" for label, value in cards)
    state = "队列已满" if s["paused"] else "存在待确认批次" if s["in_flight"] else "队列可用"
    pressure = min(100, s["pressure"]*100)
    peak = max(1, max(rates, default=0))
    bars = "".join(f'<i style="height:{max(1, 100*r/peak):.2f}%"></i>' for r in rates)
    rate = f"{rates[-1]:,.1f} 条/秒" if rates else "等待第二次采样"
    watermark = "暂无" if s["watermark_us"] is None else f'{s["watermark_us"]:,} μs'
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
{refresh}<title>TraceGraph · 流处理监控</title>
<style>
body{{margin:auto;max-width:980px;padding:5vw;color:#d4e7f0;background:#0d1924;
font:16px/1.6 system-ui,sans-serif;font-variant-numeric:tabular-nums}}
h1{{font-size:26px}} header,footer{{color:#9eb7c8}} header b{{color:#56e3ba;letter-spacing:.08em}}
section{{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px}}
div,article{{background:#162637;border-radius:9px;padding:18px}}strong{{display:block;font-size:28px}}
article{{margin:16px 0}} main{{height:100px;display:flex;align-items:end;justify-content:end;gap:3px}}
i{{width:1.5%;background:#5cd4c8}}progress{{display:block;width:100%;accent-color:#5cd4c8}}
</style><header><b>TRACEGRAPH</b>　{updated}</header>
<h1>流处理监控　·　{state}</h1><section>{cells}</section>
<article>队列压力 {pressure:.1f}%　上限 {s['capacity']:,} 条或 128 MiB
<progress value="{pressure}" max="100"></progress>
分区 {s['partitions']}　事件时间水位 {watermark}</article>
<article>最近采样的接收速率　{rate}<main>{bars}</main></article>
<footer>已发布 {s['dispatches']} 批　上次发布 {s['last_publish_size']:,} 条，
耗时 {s['last_publish_us']/1000:,.1f} ms。候选关系只用于预览，正式图以快照为准。请核对更新时间。</footer></html>"""


def watch(folder, output, *, capacity=20000, interval=3, updates=1):
    require(1 <= interval <= 3600 and 1 <= updates <= 86400)
    require(output.suffix == ".html" and not output.resolve().is_relative_to(folder.resolve()))
    if os.name == "posix":
        require(not output.parent.stat().st_mode & 0o077, "PRIVATE_DIRECTORY_REQUIRED")
    previous = identity = None
    rates = deque(maxlen=60)
    for n in range(updates):
        s = sample(folder, capacity)
        now = time.monotonic()
        if previous:
            elapsed = max(.001, now-previous[0])
            rates.append(max(0, s["received"]-previous[1])/elapsed)
        previous = now, s["received"]
        html = page(s, rates, interval if n+1 < updates else 0)
        # Atomically publish. Do not overwrite a file from another invocation.
        with tempfile.TemporaryDirectory(dir=output.parent) as work:
            item = Path(work)/"current"
            item.write_text(html, encoding="utf-8")
            item.chmod(0o600)
            if identity is None:
                os.link(item, output)
            else:
                require(os.path.samestat(identity, output.lstat()), "DESTINATION_CHANGED")
                os.replace(item, output)
            identity = output.lstat()
        if n+1 < updates:
            time.sleep(interval)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spool", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--capacity", type=int, default=20000)
    parser.add_argument("--interval", type=int, default=3)
    parser.add_argument("--updates", type=int, default=1)
    args = parser.parse_args()
    watch(args.spool, args.output, capacity=args.capacity, interval=args.interval, updates=args.updates)
