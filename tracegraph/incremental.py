"""Store encrypted checkpoint chunks, or rebuild a volume for resilience.recover."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile

from . import adapters, locker, resilience, store, vault

BLOCK = 1024 * 1024
MAX_BLOCKS = 140 * 1024
MAX_INDEX = 12 * 1024 * 1024


def _require(ok):
    if not ok:
        raise ValueError("INVALID_INCREMENTAL_BACKUP")


def _roots(volume, repo, case, receipt):
    _require(isinstance(receipt, str) and store.ID.fullmatch(receipt))
    volume, repo = map(resilience._dir, (volume, repo))
    _require(not volume.is_relative_to(repo) and not repo.is_relative_to(volume))
    store._case(volume, case)
    return volume / receipt, repo, repo / (receipt + ".index")


def _read(path, maximum):
    _require(not path.is_symlink() and path.is_file() and path.stat().st_size <= maximum)
    with path.open("rb") as stream:
        data = stream.read(maximum + 1)
    _require(0 < len(data) <= maximum)
    return data


def _put(path, data):
    """Publish a flushed inode without replacing an existing object."""
    created = False
    if not path.exists():
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            stage = Path(tmp) / "object"
            with stage.open("xb") as output:
                stage.chmod(0o600)
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            try:
                os.link(stage, path)
                created = True
            except FileExistsError:
                pass
    _require(_read(path, len(data)) == data)
    return created


def _manifest(raw, case, receipt):
    # Only filenames from the externally pinned checkpoint may become paths.
    _require(len(raw) < 4096 and sha256(raw).hexdigest() == receipt)
    meta = json.loads(raw, object_pairs_hook=store._strict_object)
    _require(isinstance(meta, dict) and meta.get("version") == 1 and meta.get("case") == case)
    archive, files = meta.get("archive"), meta.get("files")
    _require(isinstance(archive, str) and locker.ARCHIVE.fullmatch(archive))
    _require(isinstance(files, dict) and set(files) == {archive, "policy.sqlite"})
    _require(all(isinstance(v, str) and store.ID.fullmatch(v) for v in files.values()))
    return files


def _header(name, data):
    _require(data.startswith(vault.MAGIC if name.endswith(".tgcase") else b"SQLite format 3\0"))


def pack(volume, repo, case, receipt):
    """Ingest one complete generation. The small original manifest stays in the index."""
    source, repo, index = _roots(volume, repo, case, receipt)
    source = resilience._dir(source)
    raw = _read(source / "manifest.json", 4095)
    files = _manifest(raw, case, receipt)
    for name in files:
        path = source / name
        _require(not path.is_symlink() and path.is_file())
    _require(sum((source / n).stat().st_size for n in files) <= MAX_BLOCKS * BLOCK)
    resilience._validate(source, case, receipt)
    chunks = {}
    added = reused = added_bytes = reused_bytes = 0
    for name, expected in files.items():
        keys = chunks[name] = []
        check = sha256()
        with (source / name).open("rb") as stream:
            while block := stream.read(BLOCK):
                _require(added + reused < MAX_BLOCKS)
                if not keys:
                    _header(name, block)
                key = sha256(block).hexdigest()
                if _put(repo / (key + ".chunk"), block):
                    added += 1
                    added_bytes += len(block)
                else:
                    reused += 1
                    reused_bytes += len(block)
                check.update(block)
                keys.append(key)
        _require(keys and check.hexdigest() == expected)
    body = adapters.canonical(dict(version=1, manifest=raw.decode(), chunks=chunks)).encode()
    _require(len(body) <= MAX_INDEX)
    resilience._sync(repo)
    _put(index, body)
    resilience._sync(repo)
    return dict(receipt=receipt, added=added, reused=reused, added_bytes=added_bytes,
                reused_bytes=reused_bytes)


def _load(index, case, receipt):
    body = _read(index, MAX_INDEX)
    try:
        record = json.loads(body, object_pairs_hook=store._strict_object)
        _require(isinstance(record, dict) and type(record.get("version")) is int and record["version"] == 1)
        _require(set(record) == {"version", "manifest", "chunks"})
        _require(isinstance(record["manifest"], str) and adapters.canonical(record).encode() == body)
        raw = record["manifest"].encode()
        files = _manifest(raw, case, receipt)
        chunks = record["chunks"]
        _require(isinstance(chunks, dict) and set(chunks) == set(files))
        _require(all(isinstance(keys, list) and keys for keys in chunks.values()))
        _require(sum(map(len, chunks.values())) <= MAX_BLOCKS)
        _require(all(isinstance(k, str) and store.ID.fullmatch(k)
                     for keys in chunks.values() for k in keys))
    except (RecursionError, UnicodeError, ValueError):
        raise ValueError("INVALID_INCREMENTAL_BACKUP") from None
    return raw, files, chunks


def _blocks(repo, name, keys, expected):
    check = sha256()
    for i, key in enumerate(keys):
        block = _read(repo / (key + ".chunk"), BLOCK)
        _require(sha256(block).hexdigest() == key)
        _require(len(block) == BLOCK or i == len(keys) - 1)
        if not i:
            _header(name, block)
        check.update(block)
        yield block
    _require(check.hexdigest() == expected)


def materialize(volume, repo, case, receipt):
    """Reconstitute only an externally pinned checkpoint. No keys are required."""
    target, repo, index = _roots(volume, repo, case, receipt)
    _require(not target.is_symlink() and not target.exists())
    raw, files, chunks = _load(index, case, receipt)
    # Verify the ordered streams against the original receipt before allocating
    # destination space, then check each block again as it is written.
    for name in files:
        for _ in _blocks(repo, name, chunks[name], files[name]):
            pass
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        stage = Path(tmp)
        names = [*files, "manifest.json"]
        for name in names:
            with (stage / name).open("xb") as out:
                (stage / name).chmod(0o600)
                if name == "manifest.json":
                    out.write(raw)
                else:
                    out.writelines(_blocks(repo, name, chunks[name], files[name]))
                out.flush()
                os.fsync(out.fileno())
        resilience._validate(stage, case, receipt)
        resilience._sync(stage)
        # Exclusive reservation also protects pre-existing empty directories.
        # The manifest is the commit marker and always becomes visible last.
        target.mkdir(mode=0o700)
        for name in names:
            if name == "manifest.json":
                resilience._sync(target)
            os.link(stage / name, target / name)
        resilience._sync(target)
        resilience._sync(target.parent)
        resilience._validate(target, case, receipt)
    return dict(receipt=receipt, verified=True, files=len(names))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("pack", "materialize"))
    parser.add_argument("--volume", type=Path, required=True)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--case", required=True)
    parser.add_argument("--receipt", required=True)
    args = parser.parse_args()
    action = pack if args.action == "pack" else materialize
    print(json.dumps(action(args.volume, args.repo, args.case, args.receipt)))


if __name__ == "__main__":
    main()
