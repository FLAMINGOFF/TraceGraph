"""Convert private, offline artifact copies to pseudonymous observation streams."""
from __future__ import annotations
import argparse
from contextlib import closing
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
from struct import error, unpack_from
from . import store
from .adapters import canonical, _us
from .forensics import _key, _open, _u32, _u64, require, MAP, MAX_RECORDS

WINDOWS = 11644473600000000
KINDS = ("prefetch","mft","usn","chromium","firefox","amcache","shimcache","journal","volatility")
CAP = 128 * 1024**2


def _time(ticks):
    require(ticks > 0)
    return ticks//10 - WINDOWS


def _utf(data):
    text=data.decode("utf-16-le").split("\0",1)[0]
    require(text and len(text)<=1024)
    return text


def _prefetch(data):
    require(len(data)>=152 and data[4:8]==b"SCCA" and _u32(data,12)==len(data))
    version,metrics=_u32(data,0),_u32(data,84)
    fields={(17,152):(120,144,1),(23,240):(128,152,1),(26,304):(128,208,8),
            (30,304):(128,208,8),(30,296):(128,200,8),(31,296):(128,200,8)}
    require((version,metrics) in fields and len(data)>=metrics)
    start,offset,count=fields[version,metrics]
    resource=_key("prefetch",_utf(data[16:76]),_u32(data,76))
    for i in range(count):
        value=_u64(data,start+8*i)
        if value:
            yield _time(value),resource,"prefetch_timestamp",dict(run_count=_u32(data,offset),slot=i)


def _usn(data):
    pos=0
    while pos<len(data):
        require(pos+8<=len(data))
        size,major,minor=unpack_from("<IHH",data,pos)
        if not size:
            require(data[pos:pos+8]==bytes(8))
            pos+=8
            continue
        require(size%8==0 and pos+size<=len(data) and major in (2,3) and minor==0)
        entry=memoryview(data)[pos:pos+size]
        pos+=size
        width=8 if major==2 else 16
        start=8+width*2
        require(len(entry)>=start+36)
        length,offset=unpack_from("<HH",entry,start+32)
        require(offset>=start+36 and not offset%2 and not length%2 and offset+length<=size)
        name=_utf(bytes(entry[offset:offset+length]))
        ref=bytes(entry[8:8+width]).hex()
        yield (_time(_u64(entry,start+8)),_key("file_reference",ref),"usn_change",
               dict(name_digest=_key("name",name),reason=_u32(entry,start+16),version=major))


def _mft(data,record,sector):
    require(record in (1024,2048,4096) and sector in (512,4096) and not record%sector and not len(data)%record)
    for start in range(0,len(data),record):
        buf=bytearray(data[start:start+record])
        if not any(buf):
            continue
        require(buf[:4]==b"FILE")
        usa,n=unpack_from("<HH",buf,4)
        seq,_,p,flags,used,allocated=unpack_from("<HHHHII",buf,16)
        require(n==record//sector+1 and 40<=usa and usa+2*n<=p<=used<=allocated==record
                and not p%8 and usa+2*n<=sector-2)
        for i in range(1,n):
            j=i*sector-2
            require(buf[j:j+2]==buf[usa:usa+2])
            buf[j:j+2]=buf[usa+2*i:usa+2*i+2]
        # A complete MFT export starts at record zero. Do not join references across volumes.
        ref=(start//record+(seq<<48)).to_bytes(8,"little").hex()
        resource=_key("file_reference",ref)
        while True:
            require(p+4<=used)
            kind=_u32(buf,p)
            if kind==0xffffffff:
                break
            length=_u32(buf,p+4)
            require(length>=24 and not length%8 and p+length<=used)
            if kind in (0x10,0x30):
                length_value,offset=unpack_from("<IH",buf,p+16)
                require(buf[p+8]==0 and 24<=offset and length_value+offset<=length)
                val=buf[p+offset:p+offset+length_value]
                require(len(val)>=(66 if kind==0x30 else 32))
                meta=dict(allocated=bool(flags&1),directory=bool(flags&2))
                if kind==0x30:
                    end=66+val[64]*2
                    require(end<=len(val))
                    meta["name_digest"]=_key("name",_utf(val[66:end]))
                for j,field in enumerate(("created","modified","recorded","accessed")):
                    ticks=_u64(val,(8 if kind==0x30 else 0)+8*j)
                    if ticks:
                        yield _time(ticks),resource,("fn_" if kind==0x30 else "si_")+field,meta
            p+=length


def _browser(data,kind):
    # Never open the supplied database as a live file. Require a consistent standalone export.
    require(data[:16]==b"SQLite format 3\0" and data[18:20]==b"\1\1")
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(data)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,1024*1024)
        remaining=iter(range(50000))
        db.set_progress_handler(lambda: next(remaining,None) is None,1000)
        chromium=kind=="chromium"
        a,b=("visits","urls") if chromium else ("moz_historyvisits","moz_places")
        types={r[1]:r[2] for r in db.execute("PRAGMA table_list")}
        require(types.get(a)==types.get(b)=="table")
        stmt=("SELECT v.visit_time,u.url FROM visits v JOIN urls u ON v.url=u.id ORDER BY v.id" if chromium else
              "SELECT v.visit_date,u.url FROM moz_historyvisits v JOIN moz_places u ON v.place_id=u.id ORDER BY v.id")
        for value,url in db.execute(stmt+" LIMIT 100001"):
            require(type(value) is int and value>0 and isinstance(url,str) and 0<len(url)<=65536)
            yield value-(WINDOWS if chromium else 0),_key("location",url),"history_visit",{}


def _exports(data,kind):
    if kind in ("amcache","shimcache"):
        rows=csv.DictReader(io.StringIO(data.decode("utf-8-sig"),newline=""))
        require(rows.fieldnames==["Path","LastModifiedUTC"])
        for row in rows:
            require(row["Path"] and None not in row)
            yield _us(row["LastModifiedUTC"],1),_key("path",row["Path"]),kind+"_modified",{}
    elif kind=="journal":
        for line in io.BytesIO(data):
            d=json.loads(line,object_pairs_hook=store._strict_object)
            require(isinstance(d,dict) and isinstance(d["_BOOT_ID"],str) and isinstance(d["_SYSTEMD_UNIT"],str))
            t=d["__REALTIME_TIMESTAMP"]
            require(isinstance(t,str) and t.isdigit())
            yield int(t),_key("unit",d["_BOOT_ID"],d["_SYSTEMD_UNIT"]),"journal_record",{}
    else:
        tree=json.loads(data,object_pairs_hook=store._strict_object)
        require(isinstance(tree,list))
        stack=tree[::-1]
        while stack:
            row=stack.pop()
            require(isinstance(row,dict) and type(row["PID"]) is int and 0<=row["PID"]<2**32
                    and isinstance(row["ImageFileName"],str) and isinstance(row.get("__children",[]),list))
            stack.extend(reversed(row.get("__children",[])))
            t=_us(row["CreateTime"],1)
            ref=_key("process",row["PID"],t)
            yield t,ref,"process_created",dict(image_digest=_key("name",row["ImageFileName"]))
            if row.get("ExitTime"):
                exit_t=_us(row["ExitTime"],1)
                require(exit_t>=t)
                yield exit_t,ref,"process_exit",{}


def convert(source,kind,host,scope,*,record=1024,sector=512,offset_us=0):
    require(kind in KINDS and type(offset_us) is int and abs(offset_us)<=86400*1000000)
    require(all(isinstance(s,str) and s.isprintable() and s.strip() and len(s)<=128 for s in (host,scope)))
    with _open(source) as f:
        require(0<os.fstat(f.fileno()).st_size<=CAP)
        data=f.read(CAP+1)
        require(len(data)<=CAP)
    digest=hashlib.sha256(data).hexdigest()
    rows=(_browser(data,kind) if kind in ("chromium","firefox") else
          _mft(data,record,sector) if kind=="mft" else _usn(data) if kind=="usn" else
          _prefetch(data) if kind=="prefetch" else _exports(data,kind))
    result=[]
    for i,(t,ref,action,meta) in enumerate(rows):
        require(i<MAX_RECORDS and -62135596800000000<=t+offset_us<=253402300799999999)
        result.append(dict(id=_key("artifact/1",scope,host,digest,kind,i,t,offset_us,ref,action,meta),
                           scope=scope,host=host,resource=_key("scoped",host,scope,ref),time=t+offset_us,
                           original_us=t,offset_us=offset_us,action=action,source_sha256=digest,attributes=meta))
    require(result)
    return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("kind",choices=KINDS+("map",))
    p.add_argument("source",nargs="?",type=Path)
    p.add_argument("--host")
    p.add_argument("--scope")
    p.add_argument("--record",type=int,default=1024)
    p.add_argument("--sector",type=int,default=512)
    p.add_argument("--offset-us",type=int,default=0)
    args=p.parse_args()
    if args.kind=="map":
        print(canonical(MAP))
        return
    try:
        for row in convert(**vars(args)):
            print(canonical(row))
    except (OSError,TypeError,ValueError,error,OverflowError,IndexError,KeyError,RecursionError,sqlite3.Error,csv.Error):
        raise SystemExit("INVALID_ARTIFACT") from None


if __name__=="__main__":
    main()
