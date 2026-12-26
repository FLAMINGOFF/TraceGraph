"""Local training. Synthetic examples and private answer keys never enter the case graph."""
from __future__ import annotations

import secrets
import threading
import time

from .workspace7 import check

_sessions = {}
_guard = threading.Lock()
DURATIONS = (600, 420, 300, 180)
# Each case has an independent, explicitly reviewed synthetic ground truth.
# A tuple inside each group identifies interchangeable references.
SCENARIOS = (
    ("scope", "判断批量维护是否完全符合批准范围。", "Does the maintenance match the approved scope?",
     ("covered", "outside", "unknown"), "outside", ((1,), (4,)),
     "审批只包含 A 和 B。C 上的变更超出范围，尚无依据指认操作人。",
     "Only A and B were approved. C is outside scope. The operator remains unknown.",
     [(0,0,"09:00  CHG-65 · approve A, B · 09:00–09:15 UTC"),
      (0,0,"09:01  A · task package-update · CHG-65"),
      (1,0,"09:02  B · task package-update · CHG-65"),
      (2,0,"09:05  C · task package-update · CHG-65"),
      (0,1,"09:06  Inventory · C is a separate machine")]),
    ("identity", "两次登录能否归到同一目录主体？", "Do both logins map to one directory principal?",
     ("same","different","unknown"), "different", ((1,), (3,), (5,)),
     "相同别名指向两条不同的目录记录，不能由此判断背后有几个人。",
     "The aliases refer to two directory records. The number of people is unknown.",
     [(0,0,"11:04  NORTH · alias sky · account N-217"),
      (0,0,"11:04  Service health check · OK"),
      (1,0,"11:05  SOUTH · alias sky · account S-492"),
      (2,0,"11:08  Calendar · operator rotation"),
      (0,1,"11:09  Directory snapshot · N-217 → ID-A, S-492 → ID-B"),
      (1,1,"11:10  Asset list · both machines use the same proxy")]),
    ("version", "能否确认读取了版本 V2？", "Can the read be attributed to version V2?",
     ("yes", "no", "unknown"), "unknown", ((2,), (3,), (6,)),
     "时钟误差使写入完成与读取区间重叠，不能确定可见版本。",
     "The time intervals overlap after clock correction. The visible version is unresolved.",
     [(0,0,"13:00:00  store · file R · version V1"),
      (0,0,"13:01:00  store · file R · version V2"),
      (1,0,"13:01:02  worker · read R · version field absent"),
      (1,0,"13:01:04  worker · build completed"),
      (2,0,"13:02:00  scheduler · store healthy"),
      (0,1,"13:03:00  Clock audit · worker ±4s · store ±1s"),
      (2,1,"13:04:00  Summary · V2 now visible")]),
    ("content", "这些证据能否证明特定文件的内容被传递？", "Is transfer of a specific file's contents established?",
     ("yes", "no", "unknown"), "unknown", ((1,), (4,), (7,), (8,)),
     "同一进程先读后发只提供候选关系。另一输入仍然可能，接收端缺少内容比对。",
     "Read then send is a candidate relationship. Another input exists and there is no content comparison.",
     [(0,0,"15:03  H7 · process P1 · read F"),
      (0,0,"15:03  H7 · process P2 · write draft"),
      (1,0,"15:04  Queue · task assigned"),
      (1,0,"15:05  H7 · process P1 · send batch"),
      (2,0,"15:06  Gateway · batch delivered"),
      (2,0,"15:07  Store · file F last opened at 15:03"),
      (0,1,"15:04  Late log · H7 · process P1 · read G"),
      (1,1,"15:08  Receipt · byte count only · no content digest")]),
)


def play(case, sid, p, user):
    now = time.monotonic()
    owner = case, sid, p["run_id"], user
    action = p.get("action", "start")
    with _guard:
        for key in list(_sessions):
            if _sessions[key]["start"]+1800 < now:
                del _sessions[key]
        if action == "start":
            level = p.get("level", 1)
            check(type(level) is int and 1 <= level <= len(SCENARIOS))
            if len(_sessions)>=128:
                finished = next((k for k,s in _sessions.items() if "final" in s),None)
                if finished:
                    del _sessions[finished]
            check(len(_sessions)<128, "TRAINING_LIMIT")
            token = secrets.token_hex(16)
            session = _sessions[token] = dict(owner=owner, level=level, start=now, step=0, extra=False)
        else:
            token = p.get("session")
            check(isinstance(token, str) and token in _sessions and _sessions[token]["owner"]==owner,
                  "INVALID_SESSION")
            session = _sessions[token]
            level = session["level"]
        kind, cn, en, choices, answer, groups, why, reason, rows = SCENARIOS[level-1]
        elapsed = int(now-session["start"])
        remaining = max(0, DURATIONS[level-1]-elapsed)
        if "final" in session:
            check(action == "status", "TRAINING_COMPLETE")
            return session["final"]
        check(action in ("start","status","next","request","submit"))
        step = max(session["step"], min(2, elapsed//30))
        if remaining:
            if action == "next":
                step = min(2, step+1)
            if action == "request":
                session["extra"] = True
        session["step"] = step
        all_rows = [dict(number=i, text=row[2], extra=bool(row[1])) for i,row in enumerate(rows,1)]
        visible = [r for r in all_rows if rows[r["number"]-1][0] <= step and (session["extra"] or not r["extra"])]
        result = dict(session=token, level=level, scenario=kind, question=[cn,en], choices=choices, step=step,
                      remaining=remaining, extra=session["extra"], events=visible, finished=False)
        if action == "submit" or remaining == 0:
            picked = p.get("refs", []) if remaining else []
            choice = p.get("choice") if remaining else None
            check(isinstance(picked,list) and all(type(n) is int for n in picked) and
                  len(set(picked))==len(picked) and set(picked)<={e["number"] for e in visible}, "INVALID_REFERENCE")
            check(choice in choices or not remaining)
            needed = {i for g in groups for i in g}
            omitted = [g[0] for g in groups if not set(g).intersection(picked)]
            extraneous = sorted(set(picked)-needed)
            precision = (len(picked)-len(extraneous))/max(1,len(picked))
            recall = 1-len(omitted)/len(groups)
            score = 40*int(choice==answer)+30*precision+30*recall
            result.update(finished=True, expired=not remaining, answer=answer, choice=choice,
                          incorrect=answer!=choice, chosen=picked, missed=omitted, extra_refs=extraneous,
                          precision=round(precision,4), recall=round(recall,4), score=round(score),
                          elapsed=elapsed, debrief=[why,reason], events=all_rows)
            session["final"] = result
        return result
