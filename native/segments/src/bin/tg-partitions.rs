//! Paged topology experiment. Routes are read from one or more operator-mounted volumes.
use flate2::{read::GzDecoder, write::GzEncoder, Compression};
use serde::{Deserialize, Serialize};
use serde_json::json;
use sha2::{Digest, Sha256};
use std::{
    collections::{BTreeSet, HashMap, VecDeque},
    env,
    fs::{File, OpenOptions},
    io::{Read, Write},
    path::PathBuf,
    time::Instant,
};

const PAGE: u32 = 65536;
type R<T> = Result<T, Box<dyn std::error::Error>>;
#[derive(Serialize, Deserialize)]
struct Catalog {
    nodes: u32,
    edges: u64,
    volumes: u32,
    pages: Vec<String>,
}
fn need(ok: bool) -> R<()> {
    if !ok {
        return Err("invalid page".into());
    }
    Ok(())
}
fn path(paths: &[PathBuf], i: u32) -> PathBuf {
    paths[i as usize % paths.len()].join(format!("part-{i}.tgz"))
}
fn save(path: &PathBuf, buf: &[u8]) -> R<()> {
    let mut f = OpenOptions::new().create_new(true).write(true).open(path)?;
    f.write_all(buf)?;
    f.sync_all()?;
    Ok(())
}
fn row_count(n: u32, i: u32) -> u32 {
    (n - i - 1).min(5) + u32::from(i < 15)
}
fn generate(paths: &[PathBuf], n: u32) -> R<Catalog> {
    need((32..=1_000_000_000).contains(&n))?;
    let mut c = Catalog {
        nodes: n,
        edges: 0,
        volumes: paths.len() as u32,
        pages: vec![],
    };
    // Explicit 32-bit relative destinations. A short extra fanout compensates for the tail.
    for i in 0..n.div_ceil(PAGE) {
        let mut buf = Vec::with_capacity(2 << 20);
        for node in i * PAGE..((i + 1) * PAGE).min(n) {
            let count = row_count(n, node);
            buf.push(count as u8);
            for diff in 1..=count {
                buf.extend_from_slice(&diff.to_le_bytes())
            }
            c.edges += count as u64;
        }
        let mut gz = GzEncoder::new(Vec::new(), Compression::fast());
        gz.write_all(&buf)?;
        let bytes = gz.finish()?;
        c.pages.push(format!("{:x}", Sha256::digest(&bytes)));
        save(&path(paths, i), &bytes)?;
    }
    need(c.edges == n as u64 * 5)?;
    save(&paths[0].join("catalog.json"), &serde_json::to_vec(&c)?)?;
    Ok(c)
}
struct Page {
    buf: Vec<u8>,
    offset: Vec<usize>,
    links: u64,
}
fn get(paths: &[PathBuf], c: &Catalog, i: u32) -> R<Page> {
    let p = path(paths, i);
    need(!p.is_symlink() && p.metadata()?.len() < 4 << 20)?;
    let bytes = std::fs::read(p)?;
    need(format!("{:x}", Sha256::digest(&bytes)) == c.pages[i as usize])?;
    let mut buf = vec![];
    GzDecoder::new(bytes.as_slice())
        .take(3 << 20)
        .read_to_end(&mut buf)?;
    let mut offset = Vec::with_capacity(PAGE as usize);
    let mut pos = 0;
    let mut links = 0;
    for node in i * PAGE..((i + 1) * PAGE).min(c.nodes) {
        offset.push(pos);
        let len = *buf.get(pos).ok_or("short")?;
        pos += 1;
        need(len as u32 == row_count(c.nodes, node))?;
        for diff in 1..=len as u32 {
            let delta = u32::from_le_bytes(buf.get(pos..pos + 4).ok_or("short")?.try_into()?);
            need(delta == diff && delta < c.nodes - node)?;
            pos += 4;
            links += 1;
        }
    }
    need(pos == buf.len())?;
    Ok(Page { buf, offset, links })
}
fn main() -> R<()> {
    let start = Instant::now();
    let a: Vec<String> = env::args().collect();
    need(a.len() >= 4)?;
    let n: u32 = a[2].parse()?;
    let paths: Vec<PathBuf> = a[3..].iter().map(PathBuf::from).collect();
    need(paths.len() <= 64 && paths.iter().all(|p| p.is_dir() && !p.is_symlink()))?;
    let c = if a[1] == "generate" {
        generate(&paths, n)?
    } else {
        let mut bytes = vec![];
        File::open(paths[0].join("catalog.json"))?
            .take(2 << 20)
            .read_to_end(&mut bytes)?;
        serde_json::from_slice::<Catalog>(&bytes)?
    };
    need(
        (32..=1_000_000_000).contains(&c.nodes)
            && c.nodes.div_ceil(PAGE) as usize == c.pages.len()
            && c.volumes == paths.len() as u32,
    )?;
    let mut visited = BTreeSet::new();
    let mut blocks = 0;
    match a[1].as_str() {
        "generate" => {}
        "verify" => {
            let mut count = 0;
            for i in 0..c.pages.len() as u32 {
                count += get(&paths, &c, i)?.links;
            }
            need(count == c.edges && c.edges == c.nodes as u64 * 5)?;
        }
        "walk" => {
            need(n < c.nodes)?;
            let mut q = VecDeque::from([(n, 0)]);
            visited.insert(n);
            let mut cache = HashMap::new();
            while let Some((id, hops)) = q.pop_front() {
                if hops >= 6 {
                    continue;
                }
                let i = id / PAGE;
                if let std::collections::hash_map::Entry::Vacant(e) = cache.entry(i) {
                    e.insert(get(&paths, &c, i)?);
                    blocks += 1;
                }
                let p = &cache[&i];
                let at = p.offset[(id % PAGE) as usize];
                let end = at + 1 + 4 * p.buf[at] as usize;
                for v in p.buf[at + 1..end].chunks_exact(4) {
                    let child = id + u32::from_le_bytes(v.try_into()?);
                    if visited.insert(child) {
                        q.push_back((child, hops + 1));
                    }
                }
            }
        }
        _ => return Err("invalid command".into()),
    }
    println!(
        "{}",
        json!({"nodes":c.nodes,"edges":c.edges,"found":visited.len(),"blocks":blocks,
        "volumes":c.volumes,"pages":c.pages.len(),"elapsed_ms":start.elapsed().as_millis()})
    );
    Ok(())
}
