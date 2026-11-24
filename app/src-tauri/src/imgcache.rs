//! Image cache on a hub station (v1.20). Pages and covers shown by the app come from the hub
//! (`lexihub://`); each one is kept here after the first view, so the library, page strips and
//! item screens don't fetch the same image again and again over the network.
//!
//! - Previews (`?w=160|360|720|1200`) are made by the hub (small JPEGs); full-size files are cached too,
//!   up to `MAX_FILE` each.
//! - A copy checked in the last `FRESH` is shown as it is; an older one is re-checked with its ETag
//!   (the hub answers 304 without the bytes). Originals never change, so that is almost always 304.
//! - While the hub can't be reached, cached images are still shown.
//! - The whole cache stays under `LIMIT` (the least recently shown go first) and is deleted when the
//!   station is unpaired. Settings → Lexi Hub shows its size and can clear it.
use crate::hub::{is_offline, Hub};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

const FRESH: Duration = Duration::from_secs(600);
const LIMIT: u64 = 1024 * 1024 * 1024; // 1 GB
const MAX_FILE: usize = 40 * 1024 * 1024;
static PRUNED: std::sync::Mutex<Option<std::time::Instant>> = std::sync::Mutex::new(None);

pub struct Image {
    pub bytes: Vec<u8>,
    pub content_type: String,
}

pub(crate) fn key(hub_url: &str, remote: &str, w: Option<u32>) -> String {
    hex::encode(Sha256::digest(format!("{hub_url}|{remote}|{}", w.unwrap_or(0)).as_bytes()))
}

fn read_meta(p: &Path) -> Option<Value> {
    std::fs::read_to_string(p).ok().and_then(|t| serde_json::from_str(&t).ok())
}

fn write_atomic(p: &Path, b: &[u8]) -> std::io::Result<()> {
    let tmp = p.with_extension(format!("tmp{}", std::process::id()));
    std::fs::write(&tmp, b)?;
    std::fs::rename(&tmp, p)
}

fn now_s() -> u64 {
    SystemTime::now().duration_since(SystemTime::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0)
}

/// The image for `remote` (a path inside the hub's archive), from the cache when it is still right.
pub async fn get(dir: &Path, hub: &Hub, remote: &str, w: Option<u32>) -> Result<Image, String> {
    let k = key(&hub.cfg.url, remote, w);
    let sub = dir.join(&k[..2]);
    let (data, meta) = (sub.join(format!("{k}.bin")), sub.join(format!("{k}.json")));
    let cached = read_meta(&meta).filter(|_| data.is_file());
    if let Some(m) = &cached {
        let checked = m.get("checked").and_then(|c| c.as_u64()).unwrap_or(0);
        if now_s().saturating_sub(checked) < FRESH.as_secs() {
            return serve(&data, m);
        }
    }
    let etag = cached.as_ref().and_then(|m| m.get("etag").and_then(|e| e.as_str()).map(String::from));
    match hub.fetch_cond(remote, w, etag.as_deref()).await {
        Ok(None) => {
            let mut m = cached.unwrap_or(Value::Null);
            m["checked"] = json!(now_s());
            let _ = write_atomic(&meta, m.to_string().as_bytes());
            serve(&data, &m)
        }
        Ok(Some((bytes, ct, tag))) => {
            if bytes.len() <= MAX_FILE && tag.is_some() {
                let _ = std::fs::create_dir_all(&sub);
                if write_atomic(&data, &bytes).is_ok() {
                    let m = json!({"etag": tag, "content_type": ct, "checked": now_s(), "remote": remote, "w": w});
                    let _ = write_atomic(&meta, m.to_string().as_bytes());
                }
                prune_soon(dir.to_path_buf());
            }
            Ok(Image { bytes, content_type: ct })
        }
        // the hub is away: what was seen before can still be shown
        Err(e) if is_offline(&e) && cached.is_some() => serve(&data, cached.as_ref().unwrap()),
        Err(e) => Err(e),
    }
}

fn serve(data: &Path, m: &Value) -> Result<Image, String> {
    let bytes = std::fs::read(data).map_err(|e| e.to_string())?;
    // touch: recently shown images are kept longest
    let _ = std::fs::File::options().append(true).open(data).and_then(|f| f.set_modified(SystemTime::now()));
    let ct = m.get("content_type").and_then(|c| c.as_str()).unwrap_or("image/jpeg").to_string();
    Ok(Image { bytes, content_type: ct })
}

fn files(dir: &Path) -> Vec<(SystemTime, u64, PathBuf)> {
    let mut out = vec![];
    for sub in std::fs::read_dir(dir).into_iter().flatten().flatten() {
        for f in std::fs::read_dir(sub.path()).into_iter().flatten().flatten() {
            let p = f.path();
            if p.extension().and_then(|x| x.to_str()) == Some("bin") {
                if let Ok(md) = f.metadata() {
                    out.push((md.modified().unwrap_or(SystemTime::UNIX_EPOCH), md.len(), p));
                }
            }
        }
    }
    out
}

/// Keep the cache under `limit` bytes, oldest-shown first. Returns (files kept, bytes kept, removed).
pub fn prune(dir: &Path, limit: u64) -> (usize, u64, usize) {
    let mut fs = files(dir);
    fs.sort();
    let mut total: u64 = fs.iter().map(|f| f.1).sum();
    let mut removed = 0;
    for (_, size, p) in &fs {
        if total <= limit {
            break;
        }
        let _ = std::fs::remove_file(p);
        let _ = std::fs::remove_file(p.with_extension("json"));
        total -= size;
        removed += 1;
    }
    (fs.len() - removed, total, removed)
}

fn prune_soon(dir: PathBuf) {
    let mut last = PRUNED.lock().unwrap();
    if last.map_or(false, |t| t.elapsed() < Duration::from_secs(600)) {
        return;
    }
    *last = Some(std::time::Instant::now());
    std::thread::spawn(move || {
        prune(&dir, LIMIT);
    });
}

pub fn info(dir: &Path) -> Value {
    let fs = files(dir);
    json!({"files": fs.len(), "bytes": fs.iter().map(|f| f.1).sum::<u64>(), "limit": LIMIT, "folder": dir.to_string_lossy()})
}

pub fn clear(dir: &Path) {
    let _ = std::fs::remove_dir_all(dir);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn prune_keeps_the_recently_shown() {
        let dir = std::env::temp_dir().join(format!("lexi-imgcache-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("ab")).unwrap();
        for (i, name) in ["old", "mid", "new"].iter().enumerate() {
            let p = dir.join("ab").join(format!("{name}.bin"));
            std::fs::write(&p, vec![0u8; 1000]).unwrap();
            std::fs::write(p.with_extension("json"), "{}").unwrap();
            let t = SystemTime::now() - Duration::from_secs(3000 - i as u64 * 1000);
            std::fs::File::options().append(true).open(&p).unwrap().set_modified(t).unwrap();
        }
        assert_eq!(info(&dir)["bytes"], 3000);
        let (kept, bytes, removed) = prune(&dir, 2000);
        assert_eq!((kept, bytes, removed), (2, 2000, 1));
        assert!(!dir.join("ab/old.bin").exists() && !dir.join("ab/old.json").exists());
        assert!(dir.join("ab/new.bin").exists());
        clear(&dir);
        assert!(!dir.exists());
    }
}
