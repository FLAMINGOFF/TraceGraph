"""Offline metadata comparison of analyst-provided images, registry hives and process inventories."""
from __future__ import annotations

import argparse
import binascii
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import stat
import struct

from . import observed, store
from .adapters import canonical, _us

MAX_RECORDS = 100_000
DISPLAY_LIMIT = 512
MAP = dict(name="TraceGraphForensics", time_format="us",
           fields={k:k for k in ("id", "scope", "time", "host", "resource", "action")})


def require(condition):
    if not condition:
        raise ValueError("INVALID_FORENSIC_INPUT")


def _key(*parts):
    return observed.token("metadata/1", *parts)


@contextmanager
def _open(path):
    """Regular local export only. Never mount or access a device through this reader."""
    path = Path(path)
    require(not path.is_symlink() and path.is_file())
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        snapshot = os.fstat(handle.fileno())
        require(stat.S_ISREG(snapshot.st_mode))
        yield handle
        current = os.fstat(handle.fileno())
        require((current.st_size, current.st_mtime_ns, current.st_ctime_ns) ==
                (snapshot.st_size, snapshot.st_mtime_ns, snapshot.st_ctime_ns))
        require(not path.is_symlink() and os.path.samestat(current, path.stat()))


def _u32(data, position):
    return struct.unpack_from("<I", data, position)[0]


def _u64(data, position):
    return struct.unpack_from("<Q", data, position)[0]


def _block(handle, position, size):
    handle.seek(position)
    data = handle.read(size)
    require(len(data) == size)
    return data


def _partitions(handle, sector):
    """Validate and list primary MBR entries or the primary GPT and its array."""
    size = os.fstat(handle.fileno()).st_size
    require(size >= sector and size % sector == 0)
    sectors = size//sector
    mbr = _block(handle, 0, sector)
    # Containers must be explicitly exported as flattened RAW images.
    require(not mbr.startswith((b"QFI\xfb", b"KDMV", b"vhdxfile", b"conectix")))
    entries = []
    if mbr[510:512] != b"\x55\xaa":
        return dict(layout="unknown", entries=[], bytes=size)
    for i in range(4):
        pos = 446 + 16*i
        part = mbr[pos+4]
        if part:
            entries.append(dict(slot=i+1, start=_u32(mbr, pos+8), sectors=_u32(mbr, pos+12),
                                type=f"{part:02x}"))
    if not entries:
        return dict(layout="unpartitioned", entries=[], bytes=size)
    layout = "MBR"
    if any(e["type"]=="ee" for e in entries):
        layout, entries = "GPT", []
        header = bytearray(_block(handle, sector, sector))
        length = _u32(header, 12)
        require(header[:8] == b"EFI PART" and 92 <= length <= sector and _u64(header, 24) == 1)
        crc = _u32(header, 16)
        header[16:20] = bytes(4)
        require(binascii.crc32(header[:length]) == crc)
        lower, upper, offset = (_u64(header, i) for i in (40,48,72))
        count, width, expected = (_u32(header, i) for i in (80,84,88))
        require(2 <= offset < lower <= upper < sectors and 0 < count <= 4096)
        require(128 <= width <= 4096 and width & (width-1) == 0)
        require(offset*sector + count*width <= lower*sector)
        blocks = _block(handle, offset*sector, count*width)
        require(binascii.crc32(blocks) == expected)
        for i in range(count):
            pos = width*i
            if any(blocks[pos:pos+16]):
                first, last = _u64(blocks, pos+32), _u64(blocks, pos+40)
                require(lower <= first <= last <= upper)
                entries.append(dict(slot=i+1, start=first, sectors=last-first+1,
                                    type=blocks[pos:pos+16].hex()))
    bound = 1
    for part in sorted(entries,key=lambda p:p["start"]):
        require(bound <= part["start"] and part["sectors"] > 0)
        bound = part["start"] + part["sectors"]
        require(bound <= sectors)
    return dict(layout=layout, entries=entries, bytes=size)


def _images(now, prior, sector, block):
    require(sector in (512,4096) and 4096<=block<=16*1024**2 and block%sector==0)
    current = _partitions(now,sector)
    old = _partitions(prior,sector) if prior else None
    latest_hash, old_hash = hashlib.sha256(), hashlib.sha256()
    now.seek(0)
    if prior:
        prior.seek(0)
    ranges = []
    offset = differing = runs = 0
    adjacent = False
    while True:
        a = now.read(block)
        b = prior.read(block) if prior else b""
        if not a and not b:
            break
        latest_hash.update(a)
        old_hash.update(b)
        if prior and a != b:
            differing += 1
            if not adjacent:
                runs += 1
                if runs <= DISPLAY_LIMIT:
                    ranges.append(dict(resource=_key("range",offset,block), start_byte=offset,
                                       blocks=1, status="block_changed"))
            elif runs <= DISPLAY_LIMIT:
                ranges[-1]["blocks"] += 1
            adjacent = True
        else:
            adjacent = False
        offset += block
    return dict(sha256=latest_hash.hexdigest(), prior_sha256=old_hash.hexdigest() if prior else None,
                image=current, prior_image=old, sector_size=sector, block_size=block,
                different_blocks=differing if prior else None, changes=ranges,
                total_changes=runs, limited=runs>DISPLAY_LIMIT)


def _hive(handle):
    """Traverse reachable, allocated NK records. No value, class or security cells are decoded."""
    header = _block(handle,0,4096)
    size = os.fstat(handle.fileno()).st_size
    require(header[:4] == b"regf" and _u32(header,20) == 1 and _u32(header,24)>=2)
    require(_u32(header,4)==_u32(header,8))  # dirty hives need prior external reconciliation
    total = _u32(header,40)
    require(4096<=total<=size-4096 and total%4096==0 and total<=2*1024**3)
    offsets, pos = {}, 0
    # Traverse cell boundaries so offsets into padding or unallocated data cannot
    # masquerade as subkeys. Retain offsets for candidate key and list cells only.
    while pos < total:
        base = 4096+pos
        block_head = _block(handle,base,32)
        require(block_head[:4]==b"hbin" and _u32(block_head,4)==pos)
        length = _u32(block_head,8)
        require(4096<=length<=32*1024**2 and length%4096==0 and pos+length<=total)
        data = _block(handle,base,length)
        i = 32
        while i < length:
            step = struct.unpack_from("<i",data,i)[0]
            require(step != 0 and step%8==0 and i+abs(step)<=length)
            if step < 0 and data[i+4:i+6] in (b"nk",b"ri",b"li",b"lf",b"lh"):
                offsets[pos+i] = -step - 4
                require(len(offsets) <= 4*MAX_RECORDS)
            i += abs(step)
        pos += length
    seen = set()
    def cell(index):
        require(index in offsets and index not in seen and offsets[index] <= 1024**2)
        seen.add(index)
        return _block(handle,4096+index+4,offsets[index])
    def children(index, level=0):
        require(level<=8)
        body = cell(index)
        mode, count = body[:2], struct.unpack_from("<H",body,2)[0]
        width = 8 if mode in (b"lf",b"lh") else 4
        require(mode in (b"lf",b"lh",b"li",b"ri") and count>=1 and 4+count*width<=len(body))
        for i in range(count):
            entry = _u32(body,4+i*width)
            if mode == b"ri":
                yield from children(entry,level+1)
            else:
                yield entry
    todo = [(_u32(header,36),None,"root",0)]
    rows = {}
    while todo:
        index, parent_index, parent, depth = todo.pop()
        record = cell(index)
        require(depth<=512 and len(record)>=76 and record[:2]==b"nk")
        if parent_index is not None:
            require(_u32(record,16)==parent_index)
        length = struct.unpack_from("<H",record,72)[0]
        require(0<length<=1024 and 76+length<=len(record))
        name = record[76:76+length].decode("latin-1" if record[2]&32 else "utf-16le")
        key = _key(parent, name.casefold())
        count = _u32(record,20)
        require(key not in rows and len(rows)<MAX_RECORDS and count<=MAX_RECORDS)
        ticks = _u64(record,4)
        rows[key] = dict(last_write_100ns=ticks, child_keys=count, value_count=_u32(record,36))
        if count:
            acc = 0
            for child in children(_u32(record,28)):
                acc += 1
                require(acc<=count and len(todo)+len(rows)<MAX_RECORDS)
                todo.append((child,index,key,depth+1))
            require(acc==count)
    return rows


def _processes(handle):
    """Read a flat JSON process inventory. PID alone never denotes the same process."""
    cap = 32*1024**2
    require(os.fstat(handle.fileno()).st_size<=cap)
    doc = json.loads(_block(handle,0,os.fstat(handle.fileno()).st_size),object_pairs_hook=store._strict_object)
    require(isinstance(doc,list) and len(doc)<=MAX_RECORDS)
    rows = {}
    for item in doc:
        require(isinstance(item,dict) and not item.get("__children"))
        pid = item.get("PID")
        name = item.get("ImageFileName")
        start = item.get("CreateTime")
        require(type(pid) is int and 0<=pid<2**32 and isinstance(name,str) and 0<len(name)<=512)
        require(isinstance(start,str) and "T" in start)
        t = _us(start,1)
        key = _key("process",pid,t)
        require(key not in rows)
        exited = item.get("ExitTime")
        if exited is not None:
            require(isinstance(exited,str) and "T" in exited and _us(exited,1)>=t)
        rows[key] = dict(created_us=t,image_digest=_key("name",name),
                         exit_us=_us(exited,1) if exited is not None else None)
    return rows


def _inventory(reader, now, previous):
    current = reader(now)
    old = reader(previous) if previous else {}
    now.seek(0)
    if previous:
        previous.seek(0)
    changes = []
    count = 0
    for key in sorted(current.keys()|old.keys()):
        if key in old and key in current and old[key]==current[key]:
            continue
        status = ("observed" if not previous else "added" if key not in old else
                  "not_in_later_export" if key not in current else "metadata_changed")
        count += 1
        if count<=DISPLAY_LIMIT:
            changes.append(dict(resource=key,status=status,before=old.get(key),after=current.get(key)))
    return dict(sha256=hashlib.file_digest(now,"sha256").hexdigest(),
                prior_sha256=hashlib.file_digest(previous,"sha256").hexdigest() if previous else None,
                records=len(current), previous_records=len(old) if previous else None,
                total_changes=count, changes=changes, limited=count>DISPLAY_LIMIT)


def _reconstruct(handle, revision):
    """Rebuild only byte ranges explicitly supplied with an expected digest at each step."""
    import base64
    size = os.fstat(handle.fileno()).st_size
    require(0 < size <= 32*1024**2)
    raw = _block(handle,0,size)
    records = json.loads(raw,object_pairs_hook=store._strict_object)
    require(isinstance(records,list) and 1<=len(records)<=128)
    if revision is None:
        revision = len(records)
    require(type(revision) is int and 1<=revision<=len(records))
    current = bytearray()
    changes = []
    recovered = None
    total = 0
    for index,record in enumerate(records,1):
        require(isinstance(record,dict) and set(record)=={"offset","remove","insert_b64","sha256"})
        offset,remove=record["offset"],record["remove"]
        require(type(offset) is int and type(remove) is int and
                0<=offset<=len(current) and 0<=remove<=len(current)-offset)
        require(isinstance(record["insert_b64"],str))
        data=base64.b64decode(record["insert_b64"], validate=True)
        current[offset:offset+remove]=data
        total+=len(current)
        require(len(current)<=16*1024**2 and total<=256*1024**2)
        actual=hashlib.sha256(current).hexdigest()
        require(record["sha256"]==actual)
        changes.append(dict(resource=actual,status="observed",revision=index,bytes=len(current)))
        if index==revision:
            recovered=bytes(current)
    result = dict(version="tracegraph.forensics/1",kind="revisions",sha256=hashlib.sha256(raw).hexdigest(),
                  prior_sha256=None,revision=revision,bytes=len(recovered),content_sha256=changes[revision-1]["resource"],
                  changes=changes,total_changes=len(changes),limited=False)
    return result,recovered


def rebuild(source, revision=None, output=None):
    with _open(source) as handle:
        report,data = _reconstruct(handle,revision)
    # Outputs are opt-in, never selected by untrusted manifest fields.
    if output is not None:
        output=Path(output)
        require(output.suffix==".bin" and not output.exists() and not output.is_symlink())
        with os.fdopen(os.open(output,os.O_CREAT|os.O_EXCL|os.O_WRONLY|getattr(os,"O_BINARY",0),0o600),"wb") as dest:
            require(dest.write(data)==len(data))
            dest.flush()
            os.fsync(dest.fileno())
    return report


def inspect(kind, source, before=None, *, sector=512, block=1024*1024):
    if kind=="revisions":
        require(before is None)
        return rebuild(source)
    require(kind in ("disk","vm","hive","memory"))
    require(kind!="vm" or before is not None)
    with _open(source) as now, (_open(before) if before else nullcontext()) as old:
        if kind in ("disk","vm"):
            result = _images(now,old,sector,block)
        else:
            result = _inventory(_hive if kind=="hive" else _processes,now,old)
    return dict(version="tracegraph.forensics/1",kind=kind,**result)


def observations(report, host, scope, time_us):
    """Projection labels use collection time, not an inferred file modification time."""
    require(all(isinstance(s,str) and s.isprintable() and s.strip() and len(s)<=128 for s in (host,scope)))
    require(type(time_us) is int and -62135596800000000<=time_us<=253402300799999999)
    items = list(report["changes"])
    items.append(dict(resource=_key("collection",report["kind"],scope,host),
                      status="partial_inventory" if report["limited"] else "inventory"))
    for item in items:
        fingerprint = _key(report["sha256"],report["prior_sha256"],host,scope,time_us,item)
        yield dict(id=fingerprint, time=time_us, scope=scope, host=host, resource=item["resource"],
                   source_sha256=report["sha256"], prior_sha256=report["prior_sha256"],
                   action=report["kind"]+"_"+item["status"])


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("kind",choices=("map","disk","vm","hive","memory","revisions"))
    p.add_argument("source",type=Path,nargs="?")
    p.add_argument("--before",type=Path)
    p.add_argument("--sector",type=int,choices=(512,4096),default=512)
    p.add_argument("--block",type=int,default=1024*1024)
    p.add_argument("--events",action="store_true")
    p.add_argument("--revision",type=int)
    p.add_argument("--recover",type=Path)
    p.add_argument("--host")
    p.add_argument("--scope")
    p.add_argument("--time-us",type=int)
    args=p.parse_args()
    if args.kind=="map":
        print(canonical(MAP))
        return
    try:
        require(args.source is not None)
        if args.kind=="revisions":
            require(args.before is None and not (args.events and args.recover))
            result=rebuild(args.source,args.revision,args.recover)
        else:
            require(args.revision is None and args.recover is None)
            result=inspect(args.kind,args.source,args.before,sector=args.sector,block=args.block)
        if args.events:
            for item in observations(result, args.host, args.scope, args.time_us):
                print(canonical(item))
        else:
            print(canonical(result))
    except (OSError,ValueError,TypeError,OverflowError,struct.error,RecursionError):
        raise SystemExit("INVALID_FORENSIC_INPUT") from None


if __name__=="__main__":
    main()
