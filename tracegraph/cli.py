"""One-shot JSON commands and a concurrent, local stdin/stdout IPC protocol."""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import service
from .adapters import KINDS

METHODS = ('tasks','gate','request','decision','cases', 'demo', 'import', 'trace', 'search', 'evidence', 'export', 'rerun',
           'continue', 'manifest', 'reconcile', 'snapshots', 'diff', 'audit', 'transfer',
           'attest', 'seal', 'restore', 'remove', 'scan', 'analyze', 'compare', 'ask',
           'protect', 'lock', 'unlock', 'members', 'grant', 'revoke', 'note', 'notes',
           'sign', 'verify', 'counterfactual', 'models', 'poll', 'timeline', *service.SCOPE, *service.WORKBENCH,
           'lab', 'lab_export', 'knowledge', 'redact', 'review', 'annotate', 'playback')


def error_code(exc):
    if isinstance(exc, ValueError) and re.fullmatch('[A-Z_]{2,48}', str(exc)):
        return str(exc)
    return 'REQUEST_FAILED'


def serve(root, source, sink, metrics=None):
    """Newline-delimited messages. Request IDs correlate out-of-order replies."""
    from .jobs import Monitors
    active = {}
    lock = threading.Lock()
    output = threading.Lock()

    def send(request_id, **body):
        payload = json.dumps(dict(protocol=1, request_id=request_id, **body), ensure_ascii=True)
        with output:
            sink.write((payload + "\n").encode())
            sink.flush()

    def handle(i, method, params, stop):
        try:
            if method == 'watch':
                result = jobs.start(params, stop.is_set)
            elif method == 'jobs':
                result = jobs.list()
            elif method == 'control':
                result = jobs.control(params)
            else:
                if method in ('lock','protect','remove','unlock'):
                    jobs.close(params.get('case_id'))
                from contextlib import nullcontext
                with metrics.span(method) if metrics is not None else nullcontext():
                    result = service.dispatch(root, method, params, stop.is_set)
            send(i, result=result)
        except Exception as error:
            send(i, error='CANCELLED' if stop.is_set() else error_code(error))
        finally:
            with lock:
                active.pop(i, None)

    with Monitors(root) as jobs, ThreadPoolExecutor(max_workers=4) as pool:
        for line in source:
            req_id = None
            try:
                if len(line) > 2**20:
                    raise ValueError('FRAME_TOO_LARGE')
                req = json.loads(line.decode('utf-8'))
                if type(req['request_id']) is not int or req['protocol'] != 1:
                    raise ValueError('INVALID_FRAME')
                req_id = req['request_id']
                method = req['method']
                params = req.get('params', {})
                if not isinstance(params, dict) or 'sources' in params:
                    raise ValueError('INVALID_FRAME')
                if method == "cancel":
                    with lock:
                        for idx, (m, stop) in active.items():
                            if m not in ('remove', 'transfer') and idx == params.get('target', idx):
                                stop.set()
                    send(req_id, result={'cancelled': True})
                elif method in METHODS or method in ('watch', 'jobs', 'control'):
                    flag = threading.Event()
                    with lock:
                        if req_id in active or len(active) >= 32:
                            raise ValueError('BUSY')
                        active[req_id] = (method, flag)
                    pool.submit(handle, req_id, method, params, flag)
                else:
                    raise ValueError('INVALID_METHOD')
            except (KeyError, TypeError, ValueError, RecursionError) as error:
                send(req_id, error=error_code(error))
    return 0


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError('INVALID_ARGUMENTS')


def cli(argv):
    parser = Parser(prog='tracegraph', description="Offline trace investigation. For M1 use replay --help.",
                    allow_abbrev=False)
    subs = parser.add_subparsers(dest='method', required=True)
    for name in (*METHODS, 'ipc'):
        cmd = subs.add_parser(name, allow_abbrev=False)
        cmd.add_argument('--root', type=Path, default=Path(os.environ.get(
            'TRACEGRAPH_HOME', Path.home() / '.tracegraph' / 'cases')))
        if name=='ipc':
            cmd.add_argument('--metrics-dir',type=Path)
        if name in ('cases', 'demo', 'ipc'):
            continue
        if name in ("lab","lab_export"):
            cmd.add_argument("--algorithm", default="sage")
            cmd.add_argument("--corruption", type=int, default=30)
            cmd.add_argument("--percentile", type=int, default=95)
            cmd.add_argument("--seed", type=int, default=9216)
            if name=="lab_export":
                cmd.add_argument("--to", dest="path", type=Path, required=True)
            continue
        if name=="redact":
            cmd.add_argument("--file", type=Path, required=True)
            continue
        if name == "verify":
            cmd.add_argument("--from", dest="path", type=Path, required=True)
            cmd.add_argument("--fingerprint", required=True)
            cmd.add_argument("--evidence", dest="originals", type=Path, action="append", default=[])
            continue
        cmd.add_argument('--case', dest='case_id', required=True)
        cmd.add_argument('--as-user', help="unlock an encrypted case for this command only")
        if name in ('protect', 'grant', 'revoke', 'unlock'):
            cmd.add_argument('--user', required=True)
        if name == 'protect':
            cmd.add_argument('--confirm', required=True)
        if name == 'grant':
            cmd.add_argument('--role', choices=['viewer','analyst','admin'], required=True)
        if name == 'note':
            cmd.add_argument('--assignee')
            cmd.add_argument('--event', dest='event_id')
        if name in ('import', 'poll'):
            cmd.add_argument('--plugin', type=Path)
        if name == 'poll':
            cmd.add_argument('--kind', required=True, choices=sorted(KINDS))
            cmd.add_argument('--path', required=True, type=Path)
            cmd.add_argument('--interval', type=int, default=5)
            cmd.add_argument('--follow', action='store_true')
            cmd.add_argument('--offset-us', type=int, default=0)
            cmd.add_argument('--uncertainty-us', type=int, default=0)
        if name == 'models':
            cmd.add_argument('--algorithm', choices=['all','sage','gat','temporal','autoencoder','forest','transformer','sage4','rgcn','hgt','tgn',
                                'contrastive','graphmae','ensemble','extended'],default='all')
        if name in service.WORKBENCH:
            cmd.add_argument("--run", dest="run_id", required=True)
        if name in ("v7", "board", "post"):
            cmd.add_argument("--options", type=Path, help="local JSON object of operation parameters")
            if name == "v7":
                cmd.add_argument("--section", required=True,
                                 choices=["time", "lab", "correlate", "council", "memory", "training"])
                cmd.add_argument("--action")
        if name=="gate":
            cmd.add_argument("--required",action=argparse.BooleanOptionalAction,required=True)
        if name=="request":
            cmd.add_argument("--purpose",required=True,choices=["review","sign","export"])
            cmd.add_argument("--run",dest="run_id",required=True)
            cmd.add_argument("--assignee",required=True)
        if name=="decision":
            cmd.add_argument("--decision",choices=["approve","deny"],required=True)
            cmd.add_argument("--task",required=True)
        if name in ("export","sign"):
            cmd.add_argument("--task")
        if name == "operations":
            cmd.add_argument("--feed",type=Path)
            cmd.add_argument("--source",default="auto")
            cmd.add_argument("--action",default="review")
            cmd.add_argument("--assignee")
            cmd.add_argument("--alert-id")
            cmd.add_argument("--target",choices=["jira","servicenow"])
            cmd.add_argument("--unmask",dest="masked",action="store_false")
        if name == "insight":
            cmd.add_argument("--section", choices=["all","causal","coverage","agent","cloud","plan","machine","panel","reliability"], default="all")
            cmd.add_argument("--samples",type=int)
            cmd.add_argument("--gap-us",type=int)
            cmd.add_argument("--question")
            cmd.add_argument("--draft")
            cmd.add_argument("--language",choices=["en","zh"],default="zh")
            cmd.add_argument("--unmask",dest="masked",action="store_false")
            cmd.add_argument("--model",action="store_true")
            cmd.add_argument("--exclude",action="append")
            for key,kind in (("at",int),("compare-at",int),("loss",float),("prior",float)):
                cmd.add_argument("--"+key,type=kind)
        if name in service.SCOPE:
            cmd.add_argument("--host")
            cmd.add_argument("--limit", type=int)
            if name == "history":
                cmd.add_argument("--at", type=int)
                cmd.add_argument("--compare-at", type=int)
                cmd.add_argument("--bins", type=int)
            else:
                cmd.add_argument("--start",type=int)
                cmd.add_argument("--end",type=int)
            if name=="hypotheses":
                cmd.add_argument("--custom",type=Path)
                cmd.add_argument("--exclude",action="append")
                cmd.add_argument("--exclude-source",dest="exclude_sources",action="append")
                cmd.add_argument("--language", choices=("zh","en"),default="zh")
        if name == "playback":
            cmd.add_argument("--seq",type=int,required=True)
        if name in ("review","annotate"):
            cmd.add_argument("--event",dest="event_id",required=True)
            if name=="annotate":
                cmd.add_argument("--vote",choices=["normal","anomaly","unknown"],required=True)
                cmd.add_argument("--reason",required=True)
        if name == "knowledge":
            cmd.add_argument("--title",required=True)
            cmd.add_argument("--file",type=Path,required=True)
        if name == "journal":
            cmd.add_argument("--command",choices=["list","save","run"],default="list")
            cmd.add_argument("--steps",type=Path)
            cmd.add_argument("--title")
            cmd.add_argument("--language",choices=["zh","en"],default="zh")
        if name == "consult":
            cmd.add_argument("--history", type=Path)
        if name == 'counterfactual':
            cmd.add_argument("--edits",type=Path)
            cmd.add_argument('--exclude',action='append')
            cmd.add_argument('--host-offsets',type=Path,help="JSON host to signed microsecond correction")
            cmd.add_argument('--rank',action='store_true')
            cmd.add_argument('--strict',action='store_true',default=None)
        if name in ('ask','timeline'):
            cmd.add_argument('--start',type=int)
            cmd.add_argument('--end',type=int)
        if name == 'timeline':
            cmd.add_argument('--seed')
            cmd.add_argument('--limit', type=int, default=300)
            cmd.add_argument('--offset', type=int, default=0)
        if name == 'import':
            cmd.add_argument('--owner',dest='user',help="create encrypted case owned by this user")
            cmd.add_argument('--source', action='append', nargs=2, metavar=('FORMAT','PATH'),
                             help='repeatable: '+', '.join(sorted(KINDS)), required=True)
            cmd.add_argument('--sqlite-only', action='store_true')
            cmd.add_argument('--offset-us', type=int, default=0, help='signed clock correction')
            cmd.add_argument('--uncertainty-us', type=int, default=0, help='nonnegative time radius')
            continue
        cmd.add_argument('--snapshot', dest='snapshot_id')
        if name == 'search':
            cmd.add_argument('--text', default='')
            cmd.add_argument('--limit', type=int, default=100)
            cmd.add_argument('--offset', type=int, default=0)
        if name == 'evidence':
            cmd.add_argument('--event', dest='event_id', required=True)
            cmd.add_argument('--show-raw', action='store_true')
        if name == 'trace':
            cmd.add_argument('--seed', required=True)
            cmd.add_argument('--direction', choices=['forward','backward'], default='backward')
            cmd.add_argument('--strict', action='store_true')
            for arg in ('start', 'end'):
                cmd.add_argument('--'+arg, type=int, help='UTC microseconds')
        if name in ('trace','continue'):
            for arg in ('max-hops','max-events','max-edges'):
                cmd.add_argument('--'+arg, type=int)
        if name in ('rerun', 'continue', 'export', 'analyze','ask','compare','models','counterfactual','sign'):
            cmd.add_argument('--run', dest='run_id', required=True)
        if name in ('export', 'seal', 'sign'):
            cmd.add_argument('--to', dest='path', required=True, type=Path)
        if name in ('export','sign'):
            cmd.add_argument('--brief',action='store_true')
            cmd.add_argument('--event', dest='event_ids', action='append')
            cmd.add_argument('--format', dest='formats', action='append', choices=['html','pdf','docx'])
            cmd.add_argument('--privacy', choices=['standard','minimal'], default='standard')
        if name == 'restore':
            cmd.add_argument('--from', dest='path', type=Path, required=True)
        if name == 'remove':
            cmd.add_argument('--confirm', required=True, help='repeat case ID; --snapshot also required')
        if name == 'transfer':
            cmd.add_argument('--custodian', required=True, help='non-identifying custodian code')
        if name == 'diff':
            cmd.add_argument('--other-snapshot', dest='other_snapshot_id', required=True)
        if name in ('compare','clusters'):
            cmd.add_argument('--other-case', dest='other_case_id', required=True)
        if name in ('scan', 'analyze'):
            cmd.add_argument('--rules', type=Path, help='local Sigma YAML file')
        if name == 'scan':
            cmd.add_argument('--offset', type=int, default=0)
            cmd.add_argument('--limit', type=int, default=1000)
        if name == 'analyze':
            cmd.add_argument('--gnn', action='store_true')
            cmd.add_argument('--anchors', type=Path, help='JSON clock reference pairs')
        if name in ('ask','consult'):
            if name == 'ask':
                cmd.add_argument('--snapshot-search', action='store_true')
            cmd.add_argument('--question', required=True)
            cmd.add_argument('--language', choices=['en','zh'], default='zh')
            cmd.add_argument('--model', action='store_true', help='allow topic selection via local model')
    try:
        args = vars(parser.parse_args(argv))
        method = args.pop('method')
        root = args.pop('root')
        if method == 'ipc':
            if os.getenv("TRACEGRAPH_UPDATE_FEED"):
                from .updates import auto_stage
                def check_release():
                    try:
                        auto_stage()
                    except Exception:
                        # Optional update failures must never interrupt a case session.
                        print("UPDATE_NOT_STAGED",file=sys.stderr)
                threading.Thread(target=check_release,daemon=True).start()
            if args.get("metrics_dir"):
                from .telemetry import Measurements
                from contextlib import closing
                with closing(Measurements(args["metrics_dir"])) as measurements:
                    return serve(root, sys.stdin.buffer, sys.stdout.buffer, measurements)
            return serve(root, sys.stdin.buffer, sys.stdout.buffer)
        if method == 'import':
            args['sources'] = [(kind, Path(path)) for kind, path in args.pop('source')]
            if args.pop('sqlite_only'):
                args['parquet'] = False
        from getpass import getpass
        actor = args.pop('as_user', None)
        if actor:
            service.dispatch(root, 'unlock', dict(case_id=args['case_id'], user=actor,
                             password=getpass('Case passphrase: ')))
        if method == 'note':
            args['text'] = input('Note: ')
        if method == "sign" and not args.get("formats"):
            args.pop("formats", None)
        if method in ('seal','restore','protect','unlock','sign','grant') or (method=='import' and args.get('user')):
            label = ('Signing key' if method=='sign' else 'Archive' if method in ('seal','restore') else 'Member')
            args['password'] = getpass(label + ' passphrase: ')
            if method not in ('restore','unlock') and getpass('Repeat passphrase: ') != args['password']:
                raise ValueError('PASSWORD_MISMATCH')
        if method=="operations" and args.get("feed"):
            path=args["feed"]
            if path.is_symlink() or not path.is_file() or path.stat().st_size>524288:
                raise ValueError("INVALID_SOURCE")
            args["feed"]=path.read_text("utf-8")
        if method in ("knowledge", "redact"):
            src = args.pop("file")
            if src.is_symlink() or not src.is_file() or src.stat().st_size > 256*1024:
                raise ValueError("INVALID_SOURCE")
            args["text"] = src.read_text("utf-8")
        for field in ('rules','anchors','host_offsets','plugin','steps','history','custom','edits'):
            path = args.get(field)
            if path:
                if not path.is_file() or path.stat().st_size > 256*1024:
                    raise ValueError('INVALID_SOURCE')
                data = path.read_text('utf-8')
                args[field] = data if field in ('rules', 'plugin') else json.loads(data)
        follow = args.pop('follow', False)
        interval = args.pop('interval', 5)
        if not 1 <= interval <= 3600:
            raise ValueError('INVALID_RANGE')
        params = {k:v for k,v in args.items() if v is not None}
        options = params.pop("options", None)
        if options:
            from .store import _strict_object
            if options.is_symlink() or not options.is_file() or options.stat().st_size > 512 * 1024:
                raise ValueError("INVALID_SOURCE")
            body = json.loads(options.read_text("utf-8"), object_pairs_hook=_strict_object)
            if not isinstance(body, dict) or any(k.startswith("_") or k in params or k in
                    ("case_id", "run_id", "snapshot_id", "password", "user", "path") for k in body):
                raise ValueError("INVALID_PARAMETERS")
            params.update(body)
        if follow:
            import time
            try:
                while True:
                    result = service.dispatch(root, method, params)
                    print(json.dumps(result, ensure_ascii=True, separators=(',', ':')), flush=True)
                    time.sleep(interval)
            except KeyboardInterrupt:
                return 0
        result = service.dispatch(root, method, params)
        if method == 'evidence' and not args['show_raw']:
            result.pop('raw', None)
        print(json.dumps(result, ensure_ascii=True, separators=(',', ':')))
        return 0
    except Exception as error:
        print(error_code(error), file=sys.stderr)
        return 2
