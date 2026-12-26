//! Pinned ordinal batches. No network requests, arbitrary paths or raw events
//! are accepted through the worker's input channel.
use super::*;

fn scalar(b: &[u8]) -> usize {
    b.chunks_exact(4)
        .filter(|v| *v != NONE.to_le_bytes())
        .count()
}

#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn accelerated(b: &[u8]) -> usize {
    use std::arch::x86_64::*;
    let mut words = b.chunks_exact(32);
    let mut count = 0;
    for word in &mut words {
        // SAFETY: each complete chunk spans 32 bytes, no alignment required.
        let data = unsafe { _mm256_loadu_si256(word.as_ptr().cast()) };
        let vacant = _mm256_cmpeq_epi32(data, _mm256_set1_epi32(-1));
        count += 8 - (_mm256_movemask_epi8(vacant) as u32).count_ones() as usize / 4;
    }
    count + scalar(words.remainder())
}
pub(super) fn count_links(b: &[u8]) -> usize {
    #[cfg(target_arch = "x86_64")]
    if std::is_x86_feature_detected!("avx2") {
        // SAFETY: guarded by runtime instruction-set detection.
        return unsafe { accelerated(b) };
    }
    scalar(b)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    pin: String,
    ids: Vec<u32>,
    strict: bool,
}

struct Pages<'a> {
    root: &'a Path,
    cold: Option<&'a Path>,
    cache: HashMap<u32, (u64, Vec<u8>)>,
    capacity: usize,
    tick: u64,
    misses: u64,
    cold_reads: u64,
}

impl Pages<'_> {
    fn expand(&mut self, p: &Part, id: u32, strict: bool) -> R<Vec<u32>> {
        self.tick += 1;
        if !self.cache.contains_key(&p.start) {
            let dir = block(self.root, p.start);
            check(!dir.is_symlink())?;
            let file = dir.join(format!("{}.idx", p.start));
            // A broken, inaccessible or corrupt hot entry must never silently
            // fall through to a different storage tier.
            let source = match file.symlink_metadata() {
                Err(e) if e.kind() == io::ErrorKind::NotFound => {
                    let path = self.cold.ok_or("absent")?;
                    check(!block(path, p.start).is_symlink())?;
                    self.cold_reads += 1;
                    path
                }
                Err(e) => return Err(e.into()),
                Ok(_) => self.root,
            };
            let data = parents(source, p)?;
            check(count_links(&data) as u64 == p.links)?;
            if self.cache.len() >= self.capacity {
                let victim = *self.cache.iter().min_by_key(|(_, v)| v.0).ok_or("empty")?.0;
                self.cache.remove(&victim);
            }
            self.cache.insert(p.start, (self.tick, data));
            self.misses += 1;
        }
        let (last, bytes) = self.cache.get_mut(&p.start).ok_or("absent")?;
        *last = self.tick;
        let offset = (id - p.start) as usize * 8;
        let mut out = Vec::new();
        for v in bytes[offset + usize::from(strict) * 4..offset + 8].chunks_exact(4) {
            let prev = u32::from_le_bytes(v.try_into()?);
            if prev != NONE {
                check(prev < id)?;
                out.push(prev);
            }
        }
        Ok(out)
    }
}

fn part(m: &Index, id: u32) -> &Part {
    &m.parts[m.parts.partition_point(|p| p.start <= id) - 1]
}
fn worker(m: &Index, pages: &mut Pages, pin: &str, node: u32, nodes: u32) -> R<()> {
    check([1, 2, 4, 8, 16].contains(&nodes) && node < nodes)?;
    let mut input = io::stdin().lock();
    let mut output = io::stdout().lock();
    writeln!(output, "{}", json!({"ready":pin,"node":node,"nodes":nodes}))?;
    output.flush()?;
    let mut buf = Vec::new();
    loop {
        buf.clear();
        if (&mut input).take(8193).read_until(b'\n', &mut buf)? == 0 {
            return Ok(());
        }
        check(buf.len() <= 8192 && buf.ends_with(b"\n"))?;
        let req: Request = serde_json::from_slice(&buf)?;
        check(
            req.pin == pin
                && (1..=128).contains(&req.ids.len())
                && req.ids.windows(2).all(|w| w[0] < w[1]),
        )?;
        let (before, cold) = (pages.misses, pages.cold_reads);
        let mut items = Vec::new();
        for id in req.ids {
            check(id < m.rows)?;
            let p = part(m, id);
            check((p.start / PAGE) % nodes == node)?;
            items.push((id, pages.expand(p, id, req.strict)?));
        }
        let misses = pages.misses - before;
        writeln!(
            output,
            "{}",
            json!({"pin":pin,"node":node,"items":items,
                "hits":items.len() as u64-misses,"misses":misses,"cold":pages.cold_reads-cold})
        )?;
        output.flush()?;
    }
}
pub(super) fn run(root: &Path, args: &[String]) -> R<()> {
    check((7..=8).contains(&args.len()) && !root.is_symlink())?;
    let pin = &args[3];
    let raw = read(&root.join("manifest.json"), 128 << 20)?;
    check(hash(&raw) == *pin)?;
    let m = parse_manifest(&raw)?;
    drop(raw);
    let first: u32 = args[4].parse()?;
    let second: u32 = args[5].parse()?;
    let capacity: usize = args[6].parse()?;
    check((1..=256).contains(&capacity))?;
    let mut pages = Pages {
        root,
        cold: None,
        cache: HashMap::new(),
        capacity,
        tick: 0,
        misses: 0,
        cold_reads: 0,
    };
    if args[1] == "worker" {
        if let Some(path) = args.get(7) {
            let path = Path::new(path);
            check(path.is_dir() && !path.is_symlink())?;
            pages.cold = Some(path);
        }
        return worker(&m, &mut pages, pin, first, second);
    }
    let strict = args.len() == 8;
    check((!strict || args[7] == "strict") && first < m.rows && second <= 64)?;
    let mut frontier = BTreeSet::from([first]);
    let mut seen = frontier.clone();
    let mut widths = Vec::new();
    let mut scanned = BTreeSet::new();
    for _ in 0..second {
        if frontier.is_empty() {
            break;
        }
        // Sorted each round to visit each required page only once per level.
        widths.push(frontier.len());
        let mut next = BTreeSet::new();
        for id in frontier {
            let p = part(&m, id);
            scanned.insert(p.start);
            check(scanned.len() <= 256)?;
            for prev in pages.expand(p, id, strict)? {
                if seen.insert(prev) {
                    next.insert(prev);
                }
            }
            check(seen.len() <= 4096)?;
        }
        frontier = next;
    }
    println!(
        "{}",
        json!({"pin":pin,"ordinals":seen,"strict":strict,"levels":widths,
        "pages":scanned,"hits":pages.tick-pages.misses,"misses":pages.misses,
        "capacity":capacity,"strategy":"level-order/sorted-pages"})
    );
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn vector_and_scalar_counts_match() {
        let mut data = Vec::new();
        for i in 0..129u32 {
            data.extend_from_slice(&(if i % 3 == 0 { NONE } else { i }).to_le_bytes());
            assert_eq!(scalar(&data), count_links(&data));
        }
    }
}
