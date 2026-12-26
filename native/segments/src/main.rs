//! Bounded, append-only local log segments. See docs/SCALE.md for the strict input profile.
use flate2::{read::GzDecoder, write::GzEncoder, Compression};
use serde::{Deserialize, Serialize};
use serde_json::json;
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeSet, HashMap, VecDeque},
    env,
    fs::{self, File, OpenOptions},
    io::{self, BufRead, BufReader, Read, Write},
    path::{Path, PathBuf},
    thread,
    time::Instant,
};
type R<T> = Result<T, Box<dyn std::error::Error + Send + Sync>>;
const PAGE: u32 = 8192;
const NONE: u32 = u32::MAX;
fn check(b: bool) -> R<()> {
    if !b {
        return Err("unsupported input or changed segment".into());
    }
    Ok(())
}
fn hash(b: &[u8]) -> String {
    format!("{:x}", Sha256::digest(b))
}
fn save(p: &Path, b: &[u8]) -> R<()> {
    let mut f = OpenOptions::new().write(true).create_new(true).open(p)?;
    f.write_all(b)?;
    f.sync_all()?;
    Ok(())
}
fn read(p: &Path, max: u64) -> R<Vec<u8>> {
    check(!p.is_symlink() && p.is_file() && p.metadata()?.len() <= max)?;
    Ok(fs::read(p)?)
}
fn pack(raw: &[u8]) -> R<Vec<u8>> {
    let mut z = GzEncoder::new(Vec::new(), Compression::fast());
    z.write_all(raw)?;
    Ok(z.finish()?)
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Event<'a> {
    id: &'a str,
    t: i64,
    host: &'a str,
    actor: &'a str,
    object: &'a str,
    pid: Option<i64>,
    op: &'a str,
}
#[derive(Serialize, Deserialize, Default)]
struct State {
    last: Option<i64>,
    actors: HashMap<String, u32>,
    objects: HashMap<String, u32>,
}
impl State {
    fn add(&mut self, line: &[u8], idx: u32) -> R<[u32; 2]> {
        let r: Event = serde_json::from_slice(line)?;
        check(
            r.id == format!("E{idx}")
                && self.last.is_none_or(|x| x < r.t)
                && [r.actor, r.host, r.object]
                    .iter()
                    .all(|s| !s.trim().is_empty() && s.len() <= 96 && !s.contains('\0')),
        )?;
        self.last = Some(r.t);
        let _ = r.pid;
        let a = self
            .actors
            .insert(format!("{}\0{}", r.host, r.actor), idx)
            .unwrap_or(NONE);
        let object = format!("{}\0{}", r.host, r.object);
        let b = match r.op {
            "read" => self.objects.get(&object).copied().unwrap_or(NONE),
            "replace" => {
                self.objects.insert(object, idx);
                NONE
            }
            "partial" => {
                self.objects.remove(&object);
                NONE
            }
            _ => return Err("unsupported operation".into()),
        };
        check(self.actors.len() + self.objects.len() <= 500_000)?;
        Ok([a, b])
    }
}
#[derive(Serialize, Deserialize)]
struct Part {
    start: u32,
    rows: u32,
    bytes: u64,
    links: u64,
    raw: String,
    compressed: String,
    index: String,
}
#[derive(Serialize, Deserialize, Default)]
struct Index {
    version: u32,
    rows: u32,
    bytes: u64,
    links: u64,
    state: String,
    parts: Vec<Part>,
}
fn block(root: &Path, start: u32) -> PathBuf {
    root.join(format!("shard-{:04}", (start / PAGE) % 16))
}
fn page(root: PathBuf, start: u32, raw: Vec<u8>, edges: Vec<u8>) -> R<Part> {
    let folder = block(&root, start);
    let rows = (edges.len() / 8) as u32;
    let links = frontier::count_links(&edges);
    let compressed = pack(&raw)?;
    save(&folder.join(format!("{start}.gz")), &compressed)?;
    save(&folder.join(format!("{start}.idx")), &edges)?;
    Ok(Part {
        start,
        rows,
        links: links as u64,
        bytes: raw.len() as u64,
        raw: hash(&raw),
        compressed: hash(&compressed),
        index: hash(&edges),
    })
}
fn open(root: &Path) -> R<Index> {
    parse_manifest(&read(&root.join("manifest.json"), 128 << 20)?)
}
fn parse_manifest(raw: &[u8]) -> R<Index> {
    let m: Index = serde_json::from_slice(raw)?;
    let mut count = 0u32;
    let mut links = 0u64;
    let mut bytes = 0u64;
    for p in &m.parts {
        check(
            p.start == count
                && p.rows > 0
                && p.rows <= PAGE
                && p.bytes <= 32 << 20
                && p.links <= p.rows as u64 * 2,
        )?;
        count = count.checked_add(p.rows).ok_or("overflow")?;
        bytes += p.bytes;
        links += p.links;
    }
    check(m.version == 1 && count == m.rows && m.links == links && bytes == m.bytes && count > 0)?;
    Ok(m)
}
fn ingest(root: &Path, old: Option<&Path>, n: Option<u32>, input: &mut impl BufRead) -> R<()> {
    let now = Instant::now();
    check(!root.exists() && !root.is_symlink())?;
    let stage = root.with_extension("building");
    check(stage != root)?;
    fs::create_dir(&stage)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        fs::set_permissions(&stage, fs::Permissions::from_mode(0o700))?;
    }
    for i in 0..16 {
        fs::create_dir(block(&stage, i * PAGE))?;
    }
    let mut state = State::default();
    let mut m = Index {
        version: 1,
        ..Default::default()
    };
    if let Some(base) = old {
        m = open(base)?;
        let raw = read(&base.join("checkpoint.json"), 256 << 20)?;
        check(hash(&raw) == m.state)?;
        state = serde_json::from_slice(&raw)?;
        for part in &m.parts {
            for (ext, expected) in [("gz", &part.compressed), ("idx", &part.index)] {
                let path = format!("{}.{ext}", part.start);
                let src = block(base, part.start).join(&path);
                check(hash(&read(&src, 40 << 20)?) == *expected)?;
                fs::hard_link(src, block(&stage, part.start).join(path))?;
            }
        }
    }
    let first = m.rows;
    let mut pos = first;
    let mut jobs = VecDeque::new();
    loop {
        let mut raw = Vec::with_capacity(950_000);
        let mut index = Vec::with_capacity(65536);
        let start = pos;
        for _ in 0..PAGE {
            let offset = raw.len();
            if let Some(total) = n {
                if pos - first >= total {
                    break;
                }
                writeln!(
                    raw,
                    r#"{{"id":"E{}","t":{},"host":"H{}","actor":"A{}","object":"O{}","op":"{}","pid":{}}}"#,
                    pos,
                    pos,
                    (pos / 2) % 16,
                    pos % 4096,
                    (pos / 2) % 65536,
                    if pos % 2 == 0 { "replace" } else { "read" },
                    1000 + pos % 512
                )?;
            } else {
                let size = (&mut *input).take(4097).read_until(b'\n', &mut raw)?;
                if size == 0 {
                    break;
                }
                check(size <= 4096 && raw.last() == Some(&b'\n'))?;
            }
            check(pos < NONE - 1)?;
            for edge in state.add(&raw[offset..], pos)? {
                index.extend_from_slice(&edge.to_le_bytes())
            }
            pos += 1;
        }
        if pos == start {
            break;
        }
        let dir = stage.clone();
        jobs.push_back(thread::spawn(move || page(dir, start, raw, index)));
        if jobs.len() >= 4 {
            m.parts.push(
                jobs.pop_front()
                    .unwrap()
                    .join()
                    .map_err(|_| "worker failed")??,
            );
        }
    }
    for job in jobs {
        m.parts.push(job.join().map_err(|_| "worker failed")??);
    }
    check(pos > first)?;
    let raw = serde_json::to_vec(&state)?;
    m.state = hash(&raw);
    save(&stage.join("checkpoint.json"), &raw)?;
    m.rows = pos;
    m.bytes = m.parts.iter().map(|v| v.bytes).sum();
    m.links = m.parts.iter().map(|v| v.links).sum();
    let data = serde_json::to_vec(&m)?;
    save(&stage.join("manifest.json"), &data)?;
    #[cfg(unix)]
    {
        for i in 0..16 {
            File::open(block(&stage, i * PAGE))?.sync_all()?;
        }
        File::open(&stage)?.sync_all()?;
    }
    fs::rename(&stage, root)?;
    #[cfg(unix)]
    File::open(root.canonicalize()?.parent().ok_or("root")?)?.sync_all()?;
    let duration = now.elapsed().as_secs_f64();
    println!(
        "{}",
        json!({"rows":pos,"added":pos-first,"raw_bytes":m.bytes,"links":m.links,"parts":m.parts.len(),"manifest":hash(&data),"elapsed_s":duration,"events_per_s":((pos-first) as f64/duration) as u64,"synthetic":n.is_some()})
    );
    Ok(())
}
fn decoded(root: &Path, p: &Part) -> R<Vec<u8>> {
    let raw = read(
        &block(root, p.start).join(format!("{}.gz", p.start)),
        40 << 20,
    )?;
    check(hash(&raw) == p.compressed)?;
    let mut data = vec![];
    GzDecoder::new(raw.as_slice())
        .take(p.bytes + 1)
        .read_to_end(&mut data)?;
    check(p.bytes == data.len() as u64 && hash(&data) == p.raw)?;
    Ok(data)
}
fn parents(root: &Path, p: &Part) -> R<Vec<u8>> {
    let bytes = read(
        &block(root, p.start).join(format!("{}.idx", p.start)),
        65536,
    )?;
    check(bytes.len() == p.rows as usize * 8 && hash(&bytes) == p.index)?;
    Ok(bytes)
}
fn get(root: &Path, m: &Index, id: u32, depth: u32, strict: bool) -> R<BTreeSet<u32>> {
    check(id < m.rows && depth <= 64)?;
    let mut queue = VecDeque::from([(id, 0)]);
    let mut seen = BTreeSet::from([id]);
    let mut pages = HashMap::new();
    while let Some((item, d)) = queue.pop_front() {
        if d == depth {
            continue;
        }
        let p = &m.parts[m.parts.partition_point(|p| p.start <= item) - 1];
        if let std::collections::hash_map::Entry::Vacant(e) = pages.entry(p.start) {
            e.insert(parents(root, p)?);
        }
        let bytes = &pages[&p.start];
        let off = (item - p.start) as usize * 8;
        for (i, v) in bytes[off..off + 8].chunks_exact(4).enumerate() {
            let prev = u32::from_le_bytes(v.try_into()?);
            if prev == NONE || (strict && i == 0) {
                continue;
            }
            check(prev < item)?;
            if seen.insert(prev) {
                queue.push_back((prev, d + 1))
            }
        }
        check(seen.len() <= 4096 && pages.len() <= 256)?;
    }
    Ok(seen)
}
mod frontier;
fn run() -> R<()> {
    let args: Vec<String> = env::args().collect();
    check(args.len() >= 3)?;
    let root = Path::new(&args[2]);
    if matches!(args[1].as_str(), "plan" | "worker") {
        return frontier::run(root, &args);
    }
    let mut input = BufReader::new(io::stdin());
    match args[1].as_str() {
        "generate" if args.len() == 4 => {
            return ingest(root, None, Some(args[3].parse()?), &mut input)
        }
        "import" if args.len() == 3 => return ingest(root, None, None, &mut input),
        "append" if args.len() == 4 => {
            return ingest(root, Some(Path::new(&args[3])), None, &mut input)
        }
        _ => {}
    }
    let m = open(root)?;
    match args[1].as_str() {
        "verify" => {
            let mut state = State::default();
            for p in &m.parts {
                let data = decoded(root, p)?;
                let idx = parents(root, p)?;
                let mut count = 0;
                for row in data.split_inclusive(|x| *x == 10) {
                    let links = state.add(row, p.start + count)?;
                    let i = count as usize * 8;
                    check(
                        idx.get(i..i + 8) == Some(links.map(u32::to_le_bytes).concat().as_slice()),
                    )?;
                    count += 1;
                }
                check(p.rows == count)?;
            }
            let bytes = read(&root.join("checkpoint.json"), 256 << 20)?;
            check(hash(&bytes) == m.state)?;
            let saved: State = serde_json::from_slice(&bytes)?;
            check(
                state.last == saved.last
                    && state.actors == saved.actors
                    && state.objects == saved.objects,
            )?;
            println!("{}", json!({"verified":m.rows,"links":m.links}));
        }
        "trace" if args.len() == 5 || args.len() == 6 => {
            check(args.len() == 5 || args[5] == "strict")?;
            let nodes = get(
                root,
                &m,
                args[3].parse()?,
                args[4].parse()?,
                args.len() == 6,
            )?;
            println!("{}", json!({"ordinals":nodes}));
        }
        "record" if args.len() == 4 => {
            let id: u32 = args[3].parse()?;
            check(id < m.rows)?;
            let p = &m.parts[m.parts.partition_point(|p| p.start <= id) - 1];
            let bytes = decoded(root, p)?;
            io::stdout().write_all(
                bytes
                    .split_inclusive(|x| *x == 10)
                    .nth((id - p.start) as usize)
                    .ok_or("missing")?,
            )?;
        }
        "bench" if args.len() == 4 => {
            let n: usize = args[3].parse()?;
            check((1..=100).contains(&n))?;
            let t = Instant::now();
            let mut times = thread::scope(|s| -> R<Vec<u128>> {
                let mut jobs = vec![];
                let manifest = &m;
                for i in 0..n {
                    jobs.push(s.spawn(move || -> R<Vec<u128>> {
                        let mut times = vec![];
                        for j in 0..20 {
                            let seed =
                                (((j * n + i) as u64 * 104729) % manifest.rows as u64) as u32;
                            let start = Instant::now();
                            let _ = get(root, manifest, seed, 6, false)?;
                            times.push(start.elapsed().as_micros());
                        }
                        Ok(times)
                    }));
                }
                let mut times = vec![];
                for job in jobs {
                    times.extend(job.join().map_err(|_| "failed")??);
                }
                Ok(times)
            })?;
            times.sort_unstable();
            println!(
                "{}",
                json!({"workers":n,"queries":times.len(),"p95_us":times[times.len()*95/100-1],"elapsed_ms":t.elapsed().as_millis()})
            );
        }
        _ => return Err("unknown command".into()),
    }
    Ok(())
}
fn main() {
    if run().is_err() {
        eprintln!("INVALID_SEGMENT_OR_INPUT");
        std::process::exit(2)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn order_and_gaps() {
        let mut state = State::default();
        let add = |s: &mut State, i, t, op: &str| {
            s.add(format!(r#"{{"id":"E{i}","t":{t},"host":"H","actor":"P","object":"F","op":"{op}","pid":1}}"#).as_bytes(),i)
        };
        assert_eq!(add(&mut state, 0, 1, "replace").unwrap(), [NONE, NONE]);
        assert!(add(&mut state, 1, 1, "read").is_err());
        assert_eq!(add(&mut state, 1, 2, "read").unwrap(), [0, 0]);
        assert_eq!(add(&mut state, 2, 3, "partial").unwrap(), [1, NONE]);
        assert_eq!(add(&mut state, 3, 4, "read").unwrap(), [2, NONE]);
    }
}
