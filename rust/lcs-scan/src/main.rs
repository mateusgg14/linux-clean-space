use std::collections::{HashMap, HashSet};
use std::env;
use std::fs::{self, File};
use std::io::{self, Read};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::thread;

fn json_escape(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                out.push_str(&format!("\\u{:04x}", c as u32));
            }
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

/// Fast iterative directory size calculation (same filesystem, hardlink-deduped).
fn dir_size(root: &Path, same_dev: Option<u64>) -> u64 {
    let mut total: u64 = 0;
    let mut seen: HashSet<(u64, u64)> = HashSet::new();
    let mut stack: Vec<PathBuf> = vec![root.to_path_buf()];

    while let Some(dir) = stack.pop() {
        let entries = match fs::read_dir(&dir) {
            Ok(rd) => rd,
            Err(_) => continue,
        };
        for entry in entries.flatten() {
            let ft = match entry.file_type() {
                Ok(t) => t,
                Err(_) => continue,
            };
            if ft.is_symlink() {
                continue;
            }
            let meta = match entry.metadata() {
                Ok(m) => m,
                Err(_) => continue,
            };
            if let Some(dev) = same_dev {
                if meta.dev() != dev {
                    continue;
                }
            }
            if ft.is_dir() {
                stack.push(entry.path());
            } else if ft.is_file() {
                if meta.nlink() > 1 {
                    if !seen.insert((meta.dev(), meta.ino())) {
                        continue;
                    }
                }
                total = total.saturating_add(meta.len());
            }
        }
    }
    total
}

fn path_size(p: &Path) -> u64 {
    let meta = match fs::symlink_metadata(p) {
        Ok(m) => m,
        Err(_) => return 0,
    };
    if meta.file_type().is_symlink() {
        return 0;
    }
    if meta.is_file() {
        return meta.len();
    }
    if meta.is_dir() {
        return dir_size(p, Some(meta.dev()));
    }
    0
}

fn run_parallel<T: Send, R: Send, F: Fn(T) -> R + Sync>(items: Vec<T>, worker: F) -> Vec<R> {
    let n_threads = thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(4)
        .min(items.len().max(1))
        .min(16);
    let queue = Arc::new(Mutex::new(items.into_iter().enumerate().collect::<Vec<_>>()));
    let results: Arc<Mutex<Vec<(usize, R)>>> = Arc::new(Mutex::new(Vec::new()));
    let worker_ref = &worker;

    thread::scope(|s| {
        for _ in 0..n_threads {
            let q = Arc::clone(&queue);
            let res = Arc::clone(&results);
            s.spawn(move || loop {
                let next = {
                    let mut guard = q.lock().unwrap();
                    guard.pop()
                };
                match next {
                    Some((idx, item)) => {
                        let out = worker_ref(item);
                        res.lock().unwrap().push((idx, out));
                    }
                    None => break,
                }
            });
        }
    });

    let mut out = Arc::try_unwrap(results).ok().unwrap().into_inner().unwrap();
    out.sort_by_key(|(idx, _)| *idx);
    out.into_iter().map(|(_, r)| r).collect()
}

fn cmd_home_folders(home: &str, limit: usize) {
    let home_path = Path::new(home);
    let home_dev = fs::metadata(home_path).ok().map(|m| m.dev());
    let mut dirs: Vec<(String, PathBuf, bool)> = Vec::new();

    if let Ok(rd) = fs::read_dir(home_path) {
        for entry in rd.flatten() {
            let ft = match entry.file_type() {
                Ok(t) => t,
                Err(_) => continue,
            };
            if ft.is_symlink() || !ft.is_dir() {
                continue;
            }
            let name = entry.file_name().to_string_lossy().to_string();
            let hidden = name.starts_with('.');
            dirs.push((name, entry.path(), hidden));
        }
    }

    let mut sized: Vec<(String, String, u64, bool)> = run_parallel(dirs, |(name, path, hidden)| {
        let sz = dir_size(&path, home_dev);
        (name, path.to_string_lossy().to_string(), sz, hidden)
    });

    sized.retain(|x| x.2 > 0);
    sized.sort_by(|a, b| b.2.cmp(&a.2));
    sized.truncate(limit);

    let mut buf = String::from("{\"ok\":true,\"engine\":\"rust\",\"items\":[");
    for (i, (name, path, size, hidden)) in sized.iter().enumerate() {
        if i > 0 {
            buf.push(',');
        }
        buf.push_str(&format!(
            "{{\"name\":{},\"path\":{},\"size\":{},\"hidden\":{}}}",
            json_escape(name),
            json_escape(path),
            size,
            if *hidden { "true" } else { "false" }
        ));
    }
    buf.push_str("]}");
    println!("{}", buf);
}

fn cmd_du_batch(paths: Vec<String>) {
    let sized: Vec<(String, u64)> = run_parallel(paths, |p| {
        let sz = path_size(Path::new(&p));
        (p, sz)
    });
    let mut buf = String::from("{\"ok\":true,\"engine\":\"rust\",\"sizes\":{");
    for (i, (p, sz)) in sized.iter().enumerate() {
        if i > 0 {
            buf.push(',');
        }
        buf.push_str(&format!("{}:{}", json_escape(p), sz));
    }
    buf.push_str("}}");
    println!("{}", buf);
}

// Pure-Rust SHA-256 (FIPS 180-4) — zero external dependencies.
struct Sha256 {
    state: [u32; 8],
    len: u64,
    buf: [u8; 64],
    buf_len: usize,
}

const K: [u32; 64] = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

impl Sha256 {
    fn new() -> Self {
        Self {
            state: [
                0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
                0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
            ],
            len: 0,
            buf: [0u8; 64],
            buf_len: 0,
        }
    }

    fn compress(&mut self, block: &[u8; 64]) {
        let mut w = [0u32; 64];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                block[i * 4],
                block[i * 4 + 1],
                block[i * 4 + 2],
                block[i * 4 + 3],
            ]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut h] = self.state;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let t1 = h
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let t2 = s0.wrapping_add(maj);

            h = g;
            g = f;
            f = e;
            e = d.wrapping_add(t1);
            d = c;
            c = b;
            b = a;
            a = t1.wrapping_add(t2);
        }
        self.state[0] = self.state[0].wrapping_add(a);
        self.state[1] = self.state[1].wrapping_add(b);
        self.state[2] = self.state[2].wrapping_add(c);
        self.state[3] = self.state[3].wrapping_add(d);
        self.state[4] = self.state[4].wrapping_add(e);
        self.state[5] = self.state[5].wrapping_add(f);
        self.state[6] = self.state[6].wrapping_add(g);
        self.state[7] = self.state[7].wrapping_add(h);
    }

    fn update(&mut self, mut data: &[u8]) {
        self.len = self.len.wrapping_add(data.len() as u64);
        if self.buf_len > 0 {
            let take = (64 - self.buf_len).min(data.len());
            self.buf[self.buf_len..self.buf_len + take].copy_from_slice(&data[..take]);
            self.buf_len += take;
            data = &data[take..];
            if self.buf_len == 64 {
                let blk = self.buf;
                self.compress(&blk);
                self.buf_len = 0;
            }
        }
        while data.len() >= 64 {
            let blk: [u8; 64] = data[..64].try_into().unwrap();
            self.compress(&blk);
            data = &data[64..];
        }
        if !data.is_empty() {
            self.buf[..data.len()].copy_from_slice(data);
            self.buf_len = data.len();
        }
    }

    fn finish_hex(mut self) -> String {
        let bit_len = self.len.wrapping_mul(8);
        self.update(&[0x80]);
        if self.buf_len > 56 {
            let pad = [0u8; 64];
            self.update(&pad[..64 - self.buf_len]);
        }
        if self.buf_len < 56 {
            let pad = [0u8; 56];
            self.update(&pad[..56 - self.buf_len]);
        }
        self.update(&bit_len.to_be_bytes());
        let mut hex = String::with_capacity(64);
        for w in self.state {
            hex.push_str(&format!("{:08x}", w));
        }
        hex
    }
}

fn hash_file(path: &Path, partial_only: bool) -> Option<String> {
    let mut f = File::open(path).ok()?;
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 65536];
    if partial_only {
        let n = f.read(&mut buf).ok()?;
        hasher.update(&buf[..n]);
        return Some(hasher.finish_hex());
    }
    loop {
        let n = f.read(&mut buf).ok()?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Some(hasher.finish_hex())
}

/// Reads newline-separated file paths on stdin, returns parallel SHA-256 hashes (partial or full).
fn cmd_hash_files(partial: bool) {
    let mut input = String::new();
    if io::stdin().read_to_string(&mut input).is_err() {
        println!("{{\"ok\":false,\"error\":\"stdin\"}}");
        return;
    }
    let paths: Vec<String> = input
        .lines()
        .map(|l| l.trim().to_string())
        .filter(|l| !l.is_empty())
        .collect();

    let hashed: Vec<(String, Option<String>)> = run_parallel(paths, |p| {
        let h = hash_file(Path::new(&p), partial);
        (p, h)
    });

    let mut by_hash: HashMap<String, Vec<String>> = HashMap::new();
    let mut map_entries = String::new();
    let mut first = true;
    for (p, h) in hashed {
        if let Some(hex) = h {
            if !first {
                map_entries.push(',');
            }
            first = false;
            map_entries.push_str(&format!("{}:{}", json_escape(&p), json_escape(&hex)));
            by_hash.entry(hex).or_default().push(p);
        }
    }
    println!(
        "{{\"ok\":true,\"engine\":\"rust\",\"hashes\":{{{}}}}}",
        map_entries
    );
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 2 {
        eprintln!("Usage: lcs-scan [--version | home-folders <dir> [limit] | du-batch <p...> | hash-partial | hash-full]");
        std::process::exit(2);
    }
    match args[1].as_str() {
        "--version" => println!("lcs-scan 0.1.0"),
        "home-folders" => {
            if args.len() < 3 {
                std::process::exit(2);
            }
            let lim = args.get(3).and_then(|s| s.parse().ok()).unwrap_or(20);
            cmd_home_folders(&args[2], lim);
        }
        "du-batch" => {
            cmd_du_batch(args[2..].to_vec());
        }
        "hash-partial" => cmd_hash_files(true),
        "hash-full" => cmd_hash_files(false),
        _ => {
            eprintln!("Unknown subcommand: {}", args[1]);
            std::process::exit(2);
        }
    }
}
