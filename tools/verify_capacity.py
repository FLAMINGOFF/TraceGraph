"""Run a full-volume offline benchmark on independent, prepartitioned JSONL files."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time


def require(ok):
    if not ok:
        raise ValueError("CAPACITY_CHECK_FAILED")


def files(directory):
    require(directory.is_dir() and not directory.is_symlink())
    seen=set()
    for f in sorted(directory.glob("*.jsonl")):
        stat=f.stat()
        key=stat.st_dev,stat.st_ino
        require(f.is_file() and not f.is_symlink() and key not in seen and stat.st_size>0)
        seen.add(key)
        yield f,stat.st_size


def benchmark(directory,output,binary,minimum,execute):
    inputs=list(files(directory))
    total=sum(n for _,n in inputs)
    require(inputs and 1<=minimum<=10**15 and not output.exists() and not output.is_symlink())
    require(not output.resolve().is_relative_to(directory.resolve()))
    require(output.parent.is_dir())
    report=dict(bytes=total,partitions=len(inputs),minimum=minimum,verified=False,
                capacity=shutil.disk_usage(output.parent).free)
    if not execute:
        return report
    require(total>=minimum and report["capacity"]>total and binary.is_file())
    output.mkdir(mode=0o700)
    def run(command,folder,*args,source=None):
        res=subprocess.run([binary.resolve(),command,folder,*map(str,args)],stdin=source,
                           stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        require(res.returncode==0)
        return json.loads(res.stdout)
    start=time.monotonic()
    rows=links=raw=0
    digests=set()
    with (output/"verified.ndjson").open("x") as log:
        for i,(source,size) in enumerate(inputs):
            path=output/str(i)
            with source.open("rb") as fp:
                before=os.fstat(fp.fileno())
                pin=hashlib.file_digest(fp,"sha256").hexdigest()
                require(pin not in digests)
                digests.add(pin)
                fp.seek(0)
                load=run("import",path,source=fp)
                after=os.fstat(fp.fileno())
                require(before.st_mtime_ns==after.st_mtime_ns and before.st_size==after.st_size==size)
            check=run("verify",path)
            require(load["raw_bytes"]==size and check["verified"]==load["rows"]>0 and check["links"]==load["links"])
            last=load["rows"]-1
            require(last in run("trace",path,last,6)["ordinals"])
            rows+=load["rows"]
            links+=load["links"]
            raw+=size
            log.write(json.dumps(dict(input_digest=pin,part=i,**load))+"\n")
            log.flush()
            os.fsync(log.fileno())
    require(raw==total)
    report.update(verified=True,rows=rows,links=links,total_time=round(time.monotonic()-start,3))
    return report


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory",type=Path)
    p.add_argument("output",type=Path)
    p.add_argument("--minimum",type=int,default=10**12)
    p.add_argument("--binary",type=Path,default=Path("native/segments/target/release/tg-segments"))
    p.add_argument("--execute",action="store_true")
    print(json.dumps(benchmark(**vars(p.parse_args()))))
