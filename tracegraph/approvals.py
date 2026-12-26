"""Protected task assignments and optional, single-use two-person export approvals."""
import json
import secrets
import time
from . import store
from .adapters import canonical


def _allow(ok):
    if not ok:
        raise ValueError("PERMISSION_DENIED")


def handle(root, state, actor, method, params):
    base=store._case(root,state["case"])
    path=base/"decisions.json"
    _allow(not path.is_symlink())
    items=json.loads(path.read_bytes()) if path.exists() else {}
    now=time.time_ns()//1_000_000
    user=actor["user"]
    sid=state["snapshot"]
    if method=="tasks":
        return dict(required=bool(state.get("gate")),items=[row for row in items.values()
                    if user in (row["owner"],row["assignee"]) or actor["role"]=="admin"])
    if method=="gate":
        _allow(actor["role"]=="admin" and type(params.get("required")) is bool)
        state["gate"]=params["required"]
        if not state["gate"]:
            for item in items.values():
                if item["status"] in ("approved","open"):
                    item["status"]="expired"
        result=dict(enabled=state["gate"])
    elif method=="request":
        from .service import _run
        assignee=params["assignee"]
        purpose=params["purpose"]
        _allow(len(items)<5000 and purpose in ("sign","export","review") and
               actor["role"]!="viewer" and isinstance(assignee,str) and user.casefold()!=assignee.casefold()
               and assignee in state["users"] and state["users"][assignee]["role"]!="viewer"
               and (purpose=="review" or state["users"][assignee]["role"]=="admin"))
        _run(root,state["case"],sid,params["run_id"])
        task=secrets.token_hex(16)
        result=items[task]=dict(task=task,purpose=purpose,run_id=params["run_id"],snapshot_id=sid,
            assignee=assignee,owner=user,status="open",opened=now,expires=now+86400_000,
            owner_key=state["users"][user]["public"],reviewer_key=state["users"][assignee]["public"])
    else:
        key=params.get("task")
        _allow(isinstance(key,str) and key in items)
        result=items[key]
        _allow(now<result["expires"] and result["snapshot_id"]==sid and
               state["users"].get(result["assignee"],{}).get("public")==result["reviewer_key"] and
               state["users"].get(result["owner"],{}).get("public")==result["owner_key"])
        if method=="decision":
            _allow(user==result["assignee"] and result["status"]=="open" and
                   params["decision"] in ("approve","deny"))
            result.update(status="approved" if params["decision"]=="approve" else "denied",decided=now)
        else:
            _allow(result["status"]=="approved" and user==result["owner"] and result["purpose"]==method
                   and result["run_id"]==params.get("run_id") and params.get("snapshot_id",sid)==sid)
            result.update(status="used",used=now)
    path.write_text(canonical(items),encoding="utf8")
    return result
