//! Dependency-free reader and parallel preview for the TGCSR001 format.
use std::{
    collections::{BTreeSet, VecDeque},
    env,
    fs::{File, OpenOptions},
    io::{self, BufWriter, Read, Seek, SeekFrom, Write},
    thread,
    time::Instant,
};
const MAGIC: &[u8] = b"TGCSR001";
const HEADER: u64 = 28;
fn need(ok: bool) -> io::Result<()> {
    if ok {
        Ok(())
    } else {
        Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "invalid topology or argument",
        ))
    }
}
fn number(v: &str) -> io::Result<u32> {
    v.parse().map_err(|_| io::ErrorKind::InvalidInput.into())
}
fn uint(b: &[u8]) -> u32 {
    u32::from_le_bytes(b[..4].try_into().unwrap())
}

struct Reader {
    f: File,
    n: u32,
    edges: u64,
    bytes: u32,
    pos: u64,
    back: bool,
}
impl Reader {
    fn open(path: &str) -> io::Result<Self> {
        let mut f = File::open(path)?;
        let mut h = [0; 28];
        f.read_exact(&mut h)?;
        let n = uint(&h[12..]);
        let back = uint(&h[8..]);
        let edges = u64::from_le_bytes(h[16..24].try_into().unwrap());
        let bytes = uint(&h[24..]);
        let pos = HEADER + 4 * (n as u64 + 1);
        need(
            &h[..8] == MAGIC
                && back <= 1
                && n <= 1 << 30
                && edges <= bytes as u64
                && f.metadata()?.len() == pos + bytes as u64,
        )?;
        Ok(Self {
            f,
            n,
            edges,
            bytes,
            pos,
            back: back == 1,
        })
    }
    fn row(
        &mut self,
        id: u32,
        strict: bool,
        mut visit: impl FnMut(u32, u32) -> bool,
    ) -> io::Result<bool> {
        need(id < self.n)?;
        let mut loc = [0; 8];
        self.f.seek(SeekFrom::Start(HEADER + 4 * id as u64))?;
        self.f.read_exact(&mut loc)?;
        let (a, b) = (uint(&loc), uint(&loc[4..]));
        need(a <= b && b <= self.bytes)?;
        self.f.seek(SeekFrom::Start(self.pos + a as u64))?;
        let mut remaining = (b - a) as usize;
        let mut buf = [0; 4096];
        let (mut value, mut shift) = (0u32, 0u32);
        while remaining > 0 {
            let len = remaining.min(buf.len());
            self.f.read_exact(&mut buf[..len])?;
            remaining -= len;
            for &v in &buf[..len] {
                need(shift < 28 || v <= 15)?;
                value |= ((v & 127) as u32) << shift;
                if v >= 128 {
                    shift += 7;
                    continue;
                }
                need(shift == 0 || v != 0)?;
                let d = 1 + (value >> 2);
                let other = if self.back {
                    id.checked_sub(d)
                } else {
                    id.checked_add(d)
                };
                let dst = other
                    .filter(|x| *x < self.n)
                    .ok_or(io::ErrorKind::InvalidData)?;
                let kind = value & 3;
                if !(strict && kind == 0) && !visit(dst, kind) {
                    return Ok(false);
                }
                value = 0;
                shift = 0;
            }
        }
        need(shift == 0)?;
        Ok(true)
    }
    fn walk(
        &mut self,
        seed: u32,
        hops: u32,
        strict: bool,
    ) -> io::Result<(BTreeSet<u32>, usize, bool)> {
        need(seed < self.n && hops <= 100)?;
        let mut queue = VecDeque::from([(seed, 0)]);
        let mut visited = BTreeSet::from([seed]);
        let mut links = 0;
        while let Some((key, depth)) = queue.pop_front() {
            let complete = self.row(key, strict, |dst, _| {
                if links == 600 {
                    return false;
                }
                if !visited.contains(&dst) {
                    if depth == hops || visited.len() == 300 {
                        return false;
                    }
                    visited.insert(dst);
                    queue.push_back((dst, depth + 1))
                }
                links += 1;
                true
            })?;
            if !complete {
                return Ok((visited, links, true));
            }
        }
        Ok((visited, links, false))
    }
    fn inspect(&mut self) -> io::Result<()> {
        let mut buf = vec![0u8; 1 << 20];
        let mut last = 0;
        let mut offset_count = 0;
        while offset_count <= self.n {
            let count = (self.n + 1 - offset_count).min((buf.len() / 4) as u32);
            let part = &mut buf[..count as usize * 4];
            self.f.read_exact(part)?;
            for pair in part.chunks_exact(4) {
                let v = uint(pair);
                need(v >= last && v <= self.bytes && (offset_count > 0 || v == 0))?;
                last = v;
                offset_count += 1;
            }
        }
        need(last == self.bytes)?;
        let mut found = 0u64;
        loop {
            let n = self.f.read(&mut buf)?;
            if n == 0 {
                break;
            }
            found += ends(&buf[..n]);
        }
        need(found == self.edges)
    }
}

// Count the terminating bytes of delta-varints. Runtime detection keeps non-AVX2 hosts portable.
fn ends(bytes: &[u8]) -> u64 {
    #[cfg(target_arch = "x86_64")]
    if std::is_x86_feature_detected!("avx2") {
        // SAFETY: the instruction set was checked, and only complete 32-byte chunks are read.
        return unsafe { ends_avx(bytes) };
    }
    scalar(bytes)
}
fn scalar(bytes: &[u8]) -> u64 {
    bytes.iter().map(|&v| u64::from(v < 128)).sum()
}
#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn ends_avx(bytes: &[u8]) -> u64 {
    use std::arch::x86_64::*;
    let mut chunks = bytes.chunks_exact(32);
    let mut n = 0;
    for part in &mut chunks {
        // SAFETY: chunks_exact provides 32 accessible bytes. The load need not be aligned.
        let v = unsafe { _mm256_loadu_si256(part.as_ptr().cast()) };
        n += _mm256_movemask_epi8(v).count_zeros() as u64;
    }
    n + scalar(chunks.remainder())
}

// Fixed-degree synthetic DAG with a short tail. No original event payloads.
fn generate(path: &str, n: u32) -> io::Result<()> {
    need((32..=200_000_000).contains(&n))?;
    let mut out = BufWriter::with_capacity(
        1 << 20,
        OpenOptions::new().write(true).create_new(true).open(path)?,
    );
    let edges = n as u64 * 5;
    out.write_all(MAGIC)?;
    for v in [0, n] {
        out.write_all(&v.to_le_bytes())?
    }
    out.write_all(&edges.to_le_bytes())?;
    out.write_all(&(edges as u32).to_le_bytes())?;
    let degree = |i: u32| (n - i - 1).min(5) + u32::from(i < 15);
    let mut at = 0u32;
    for i in 0..n {
        out.write_all(&at.to_le_bytes())?;
        at += degree(i);
    }
    need(at as u64 == edges)?;
    out.write_all(&at.to_le_bytes())?;
    for i in 0..n {
        let row = [0, 5, 10, 15, 16, 21];
        out.write_all(&row[..degree(i) as usize])?;
    }
    out.flush()?;
    out.get_ref().sync_all()
}
fn main() -> io::Result<()> {
    let args = env::args().collect::<Vec<_>>();
    let a = &args[1..];
    need(a.len() >= 2)?;
    let path = &a[1];
    let start = Instant::now();
    match (a[0].as_str(), a.len()) {
        ("generate", 3) => generate(path, number(&a[2])?)?,
        ("inspect", 2) => {
            let mut r = Reader::open(path)?;
            r.inspect()?;
            println!(
                "{{\"nodes\":{},\"edges\":{},\"elapsed_us\":{}}}",
                r.n,
                r.edges,
                start.elapsed().as_micros()
            );
        }
        ("walk", 5) => {
            let strict = number(&a[4])?;
            need(strict <= 1)?;
            let (nodes, count, limited) =
                Reader::open(path)?.walk(number(&a[2])?, number(&a[3])?, strict == 1)?;
            println!(
                "{{\"nodes\":{:?},\"links\":{},\"limited\":{}}}",
                nodes.into_iter().collect::<Vec<_>>(),
                count,
                limited
            );
        }
        ("bench", 4) => {
            let (count, workers) = (number(&a[2])?, number(&a[3])?);
            need((1..=100000).contains(&count) && (1..=32).contains(&workers))?;
            let mut tasks = Vec::new();
            for worker in 0..workers {
                let path = path.clone();
                tasks.push(thread::spawn(move || -> io::Result<Vec<u128>> {
                    let mut reader = Reader::open(&path)?;
                    need(reader.n > 0)?;
                    let mut times = Vec::new();
                    for i in (worker..count).step_by(workers as usize) {
                        let seed = (u64::from(i) * 15485863 % u64::from(reader.n)) as u32;
                        let clock = Instant::now();
                        let _ = reader.walk(seed, 6, false)?;
                        times.push(clock.elapsed().as_micros());
                    }
                    Ok(times)
                }));
            }
            let mut times = Vec::new();
            for t in tasks {
                times.extend(t.join().map_err(|_| io::ErrorKind::Other)??)
            }
            times.sort_unstable();
            println!(
                "{{\"queries\":{},\"workers\":{},\"p50_us\":{},\"p95_us\":{},\"elapsed_us\":{}}}",
                count,
                workers,
                times[(times.len() - 1) / 2],
                times[(times.len() * 95).div_ceil(100) - 1],
                start.elapsed().as_micros()
            );
        }
        _ => need(false)?,
    }
    Ok(())
}
#[cfg(test)]
mod tests {
    #[test]
    fn tails() {
        let data: Vec<_> = (0..1027).map(|x| (x * 17) as u8).collect();
        for i in 0..data.len() {
            assert_eq!(super::ends(&data[i..]), super::scalar(&data[i..]))
        }
    }
}
