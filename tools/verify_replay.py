"""Black-box contract for TraceGraph M1. Uses synthetic input only, never sends the oracle to the engine."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile
ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / 'fixtures'
def check(val):
    """Strict projection. Deterministic ordering is part of the interface."""
    need={'events','links','context','issues','truncated'}
    if not isinstance(val,dict) or set(val)!=need or type(val['truncated']) is not bool:
        raise ValueError('incorrect keys or truncated flag')
    for key in ('events','issues','context'):
        a=val[key]
        if not isinstance(a,list) or not all(isinstance(i,str) for i in a) or len(set(a))!=len(a):
            raise ValueError(key+' needs unique strings')
    if not val['events'] or set(val['context']) & set(val['events']):
        raise ValueError('seed required and context must be disjoint')
    seen=set()
    for l in val['links']:
        if not isinstance(l,list) or len(l)!=3 or l[2] not in ('actor','version'):
            raise ValueError('incorrect link')
        a,b,kind=l
        if a not in val['events']+val['context'] or b not in val['events'] or a==b or tuple(l) in seen:
            raise ValueError('unexpected link endpoints or duplicate')
        seen.add(tuple(l))
    return val

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--fixtures-only',action='store_true',help='Validate references and contract shape. Does not test the product.')
    args=ap.parse_args()
    folders=sorted(p for p in FIX.iterdir() if p.is_dir() and p.name[:2].isdigit())
    if [int(p.name.split('_')[0]) for p in folders]!=list(range(1,15)):
        print('Required 14 fixtures not found.',file=sys.stderr); return 2
    failed=0
    for p in folders:
        try:
            data=(p/'events.jsonl').read_bytes()
            query=(p/'query.json').read_bytes()
            oracle=check(json.loads((p/'expected.json').read_bytes()))
            q=json.loads(query)
            rows=[json.loads(l) for l in data.splitlines()]
            records={}
            for r in rows:
                if records.setdefault(r['id'],r)!=r: raise ValueError('fixture has conflicting duplicates')
            if q['seed'] not in oracle['events'] or not set(oracle['events']+oracle['context'])<=set(records):
                raise ValueError('oracle has dangling IDs')
            if not all(q['start']<=records[k]['t']<q['end'] for k in oracle['events']):
                raise ValueError('time range')
            if not all(records[k]['t']<q['start'] for k in oracle['context']):
                raise ValueError('context range')
            if not all(records[a]['t']<records[b]['t'] for a,b,_ in oracle['links']):
                raise ValueError('inverted link')
            if not args.fixtures_only:
                with tempfile.TemporaryDirectory() as tmp:
                    d=Path(tmp)
                    (d/'input.jsonl').write_bytes(data)
                    (d/'query.json').write_bytes(query)
                    proc=subprocess.run([sys.executable,'-m','tracegraph','replay','--input',str(d/'input.jsonl'),'--query',str(d/'query.json')],capture_output=True,cwd=ROOT,timeout=30)
                if proc.returncode: raise ValueError('engine exit '+str(proc.returncode)+': '+proc.stderr.decode('utf-8','replace')[:300])
                result=check(json.loads(proc.stdout))
                if result!=oracle:
                    raise ValueError('different fields '+', '.join(k for k in oracle if oracle[k]!=result[k]))
            print('OK',p.name)
        except (ValueError,KeyError,OSError,TypeError,subprocess.TimeoutExpired) as e:
            print('FAIL',p.name,str(e),file=sys.stderr); failed+=1
    print('Fixture integrity only.' if args.fixtures_only else 'M1 contract.',len(folders)-failed,'/',len(folders))
    return 1 if failed else 0
if __name__=='__main__': sys.exit(main())
