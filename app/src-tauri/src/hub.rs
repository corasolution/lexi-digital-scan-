//! Lexi Hub client (multi-station phase 1): this station talks to a hub over HTTPS instead of
//! running its own engine.
//!
//! Pairing code: `lexihub:https://10.10.0.5:8443#<station token>.<16 hex of the hub CA SHA-256>`.
//! The first request fetches the CA without trusting it, checks its fingerprint against the code,
//! and every request after that trusts ONLY that CA (`tls_certs_only`): certificate pinning, no
//! warning for staff to click through and nothing to install in the OS.
//!
//! The React app does not change: `engine_call` is routed here, local files named in
//! `item.add_files` / `scan.capture` / … are uploaded first (SHA-256 checked by the hub), outputs
//! (export packages, MARC files, labels, EAD) are downloaded to where the user chose, images load
//! through the `lexihub://` protocol, and the hub's events stream into `engine://event`.

use futures_util::StreamExt;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;
use tokio::io::AsyncWriteExt;
use tokio::sync::Mutex;

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct HubConfig {
    pub url: String,
    pub token: String,
    pub ca_pem: String,
    pub station: String,
}

/// RPC params that name a file on THIS computer: uploaded first, replaced by the hub's ref.
const UPLOADS: &[(&str, &str)] = &[
    ("item.add_files", "files"),
    ("scan.capture", "path"),
    ("scan.detect", "path"),
    ("session.target", "path"),
];
/// Outputs the hub writes into its exports/ folder; the result is downloaded to `param` here.
const OUTPUT_FILE: &[(&str, &str)] = &[("records.export", "dest"), ("labels.pdf", "dest"), ("ead.export", "dest")];
const OUTPUT_DIR: &[(&str, &str)] = &[("export.run", "dest_dir"), ("storage.dip", "dest_dir")];

pub(crate) fn ensure_crypto() {
    let _ = rustls::crypto::ring::default_provider().install_default();
}

pub fn parse_pairing(code: &str) -> Result<(String, String, String), String> {
    let code = code.trim();
    let rest = code.strip_prefix("lexihub:").ok_or("a pairing code starts with lexihub:")?;
    let (url, frag) = rest.split_once('#').ok_or("the pairing code is incomplete (no #)")?;
    let (token, fp) = frag.rsplit_once('.').ok_or("the pairing code is incomplete (no fingerprint)")?;
    if !url.starts_with("https://") {
        return Err("the hub address must start with https://".into());
    }
    if fp.len() != 16 || !fp.chars().all(|c| c.is_ascii_hexdigit()) || token.len() < 20 {
        return Err("the pairing code is damaged — copy it again from the hub".into());
    }
    Ok((url.trim_end_matches('/').to_string(), token.to_string(), fp.to_ascii_lowercase()))
}

fn pem_to_der(pem: &str) -> Result<Vec<u8>, String> {
    use rustls::pki_types::{pem::PemObject, CertificateDer};
    CertificateDer::from_pem_slice(pem.as_bytes())
        .map(|c| c.as_ref().to_vec())
        .map_err(|e| format!("the hub sent no valid CA certificate: {e}"))
}

fn pinned_client(ca_pem: &str) -> Result<reqwest::Client, String> {
    ensure_crypto();
    let ca = reqwest::Certificate::from_pem(ca_pem.as_bytes()).map_err(|e| e.to_string())?;
    reqwest::Client::builder()
        .tls_certs_only([ca])
        .connect_timeout(Duration::from_secs(10))
        .build()
        .map_err(|e| e.to_string())
}

/// Pair this station: fetch + check the CA, open a first session to prove the token.
pub async fn pair(code: &str) -> Result<HubConfig, String> {
    ensure_crypto();
    let (url, token, fp) = parse_pairing(code)?;
    let raw = reqwest::Client::builder()
        .danger_accept_invalid_certs(true) // ONLY to fetch the CA, which is then checked below
        .connect_timeout(Duration::from_secs(10))
        .build()
        .map_err(|e| e.to_string())?;
    let pem = raw
        .get(format!("{url}/hub/ca.pem"))
        .send()
        .await
        .map_err(|e| format!("cannot reach the hub at {url}: {e}"))?
        .text()
        .await
        .map_err(|e| e.to_string())?;
    let got = hex::encode(Sha256::digest(pem_to_der(&pem)?));
    if !got.starts_with(&fp) {
        return Err(format!(
            "the hub's certificate does not match the pairing code ({}… ≠ {fp}) — someone may be \
             intercepting the network; do not connect, tell the hub admin",
            &got[..16]
        ));
    }
    let hub = Hub::new(HubConfig { url, token, ca_pem: pem, station: String::new() })?;
    let res = hub.open_session().await?;
    let station = res.get("station").and_then(|s| s.as_str()).unwrap_or("").to_string();
    Ok(HubConfig { station, ..hub.cfg.clone() })
}

pub struct Hub {
    pub cfg: HubConfig,
    client: reqwest::Client,
    session: Mutex<Option<String>>,
    sending: Mutex<std::collections::HashSet<String>>,
    online: std::sync::atomic::AtomicBool,
}

/// The error says the hub could not be reached (not that it refused): capture-only mode (phase 3).
pub fn is_offline(e: &str) -> bool {
    e.starts_with("cannot reach the Lexi Hub") || e.starts_with("lost the connection to the Lexi Hub")
}

/// A provisional item's file in the spool (`<spool>/provisional/<id>.json`), once checked.
fn prov_file(dir: &Path, id: &str) -> Option<PathBuf> {
    let ok = id.starts_with("prov-") && id.len() < 70 && id[5..].chars().all(|c| c.is_ascii_hexdigit() || c == '-');
    ok.then(|| dir.join("provisional").join(format!("{id}.json")))
}

impl Hub {
    pub fn new(cfg: HubConfig) -> Result<Self, String> {
        let client = pinned_client(&cfg.ca_pem)?;
        Ok(Hub { cfg, client, session: Mutex::new(None), sending: Mutex::new(Default::default()),
                 online: std::sync::atomic::AtomicBool::new(true) })
    }

    /// Whether the last request reached the hub (false = capture-only mode on this station).
    pub fn is_online(&self) -> bool {
        self.online.load(std::sync::atomic::Ordering::Relaxed)
    }

    fn mark<T>(&self, r: &Result<T, String>) {
        let off = matches!(r, Err(e) if is_offline(e));
        self.online.store(!off, std::sync::atomic::Ordering::Relaxed);
    }

    async fn open_session(&self) -> Result<Value, String> {
        let r = self
            .client
            .post(format!("{}/hub/session", self.cfg.url))
            .header("Authorization", format!("Station {}", self.cfg.token))
            .body("")
            .send()
            .await
            .map_err(|e| format!("cannot reach the Lexi Hub ({}): {e}", self.cfg.url))?;
        let status = r.status();
        let v: Value = r.json().await.map_err(|e| e.to_string())?;
        if !status.is_success() {
            return Err(err_msg(&v));
        }
        *self.session.lock().await = v.get("session").and_then(|s| s.as_str()).map(String::from);
        Ok(v)
    }

    async fn session(&self) -> Result<String, String> {
        if let Some(s) = self.session.lock().await.clone() {
            return Ok(s);
        }
        self.open_session().await?;
        self.session.lock().await.clone().ok_or_else(|| "no session".into())
    }

    /// One RPC; a 401 (hub restarted / idle session) opens a new session and retries once.
    pub async fn rpc(&self, method: &str, params: &Value) -> Result<Value, String> {
        let r = self.rpc_once(method, params).await;
        self.mark(&r);
        r
    }

    async fn rpc_once(&self, method: &str, params: &Value) -> Result<Value, String> {
        for attempt in 0..2 {
            let s = self.session().await?;
            let r = self
                .client
                .post(format!("{}/rpc", self.cfg.url))
                .bearer_auth(&s)
                .json(&json!({ "method": method, "params": params }))
                .send()
                .await
                .map_err(|e| format!("lost the connection to the Lexi Hub: {e}"))?;
            if r.status() == reqwest::StatusCode::UNAUTHORIZED && attempt == 0 {
                *self.session.lock().await = None;
                continue;
            }
            let status = r.status();
            let v: Value = r.json().await.map_err(|e| e.to_string())?;
            if !status.is_success() || v.get("error").is_some() {
                return Err(err_msg(&v));
            }
            return Ok(v.get("result").cloned().unwrap_or(Value::Null));
        }
        Err("the Lexi Hub refused this station's session".into())
    }

    /// Upload a local file; returns the hub's `upload:<id>/<name>` ref.
    pub async fn upload(&self, path: &Path) -> Result<String, String> {
        let p = path.to_path_buf();
        let (sha, len) = tokio::task::spawn_blocking(move || -> Result<(String, u64), String> {
            let mut f = std::fs::File::open(&p).map_err(|e| e.to_string())?;
            let mut h = Sha256::new();
            let n = std::io::copy(&mut f, &mut h).map_err(|e| e.to_string())?;
            Ok((hex::encode(h.finalize()), n))
        })
        .await
        .map_err(|e| e.to_string())??;
        let name = path.file_name().and_then(|n| n.to_str()).unwrap_or("file");
        for attempt in 0..2 {
            let file = tokio::fs::File::open(path).await.map_err(|e| e.to_string())?;
            let body = reqwest::Body::wrap_stream(tokio_util::io::ReaderStream::new(file));
            let s = self.session().await?;
            let r = self
                .client
                .put(format!("{}/upload?name={}", self.cfg.url, enc(name)))
                .bearer_auth(&s)
                .header("X-Sha256", &sha)
                .header("Content-Length", len)
                .body(body)
                .send()
                .await
                .map_err(|e| format!("lost the connection to the Lexi Hub (upload of {name}): {e}"))?;
            if r.status() == reqwest::StatusCode::UNAUTHORIZED && attempt == 0 {
                *self.session.lock().await = None;
                continue;
            }
            let status = r.status();
            let v: Value = r.json().await.map_err(|e| e.to_string())?;
            if !status.is_success() {
                return Err(err_msg(&v));
            }
            return v.get("ref").and_then(|r| r.as_str()).map(String::from).ok_or("the hub sent no upload ref".into());
        }
        Err("the Lexi Hub refused this station's session".into())
    }

    /// GET /file, optionally a preview (`w`) and conditional on the ETag the station already holds.
    /// `Ok(None)` = not modified (304): the cached copy is still right.
    pub async fn fetch_cond(&self, remote: &str, w: Option<u32>, etag: Option<&str>)
        -> Result<Option<(Vec<u8>, String, Option<String>)>, String> {
        let s = self.session().await?;
        let mut url = format!("{}/file?path={}", self.cfg.url, enc(remote));
        if let Some(w) = w {
            url.push_str(&format!("&w={w}"));
        }
        let mut req = self.client.get(url).bearer_auth(&s);
        if let Some(t) = etag {
            req = req.header("If-None-Match", t);
        }
        let r = req.send().await.map_err(|e| format!("lost the connection to the Lexi Hub: {e}"));
        self.mark(&r);
        let r = r?;
        if r.status() == reqwest::StatusCode::NOT_MODIFIED {
            return Ok(None);
        }
        if r.status() == reqwest::StatusCode::UNAUTHORIZED {
            *self.session.lock().await = None;
        }
        if !r.status().is_success() {
            let v: Value = r.json().await.unwrap_or(Value::Null);
            return Err(err_msg(&v));
        }
        let ct = r.headers().get("content-type").and_then(|c| c.to_str().ok()).unwrap_or("application/octet-stream").to_string();
        let tag = r.headers().get("etag").and_then(|c| c.to_str().ok()).map(String::from);
        let b = r.bytes().await.map_err(|e| format!("lost the connection to the Lexi Hub: {e}"))?;
        Ok(Some((b.to_vec(), ct, tag)))
    }

    /// GET /file — the bytes and content type of a file inside the hub's archive (no cache).
    #[allow(dead_code)] // the app goes through imgcache; kept for tools and the live-hub test
    pub async fn fetch(&self, remote: &str) -> Result<(Vec<u8>, String), String> {
        let r = self.get_file(remote).await?;
        let ct = r.headers().get("content-type").and_then(|c| c.to_str().ok()).unwrap_or("application/octet-stream").to_string();
        let b = r.bytes().await.map_err(|e| e.to_string())?;
        Ok((b.to_vec(), ct))
    }

    async fn get_file(&self, remote: &str) -> Result<reqwest::Response, String> {
        let s = self.session().await?;
        let r = self
            .client
            .get(format!("{}/file?path={}", self.cfg.url, enc(remote)))
            .bearer_auth(&s)
            .send()
            .await
            .map_err(|e| format!("lost the connection to the Lexi Hub: {e}"))?;
        if !r.status().is_success() {
            let v: Value = r.json().await.unwrap_or(Value::Null);
            return Err(err_msg(&v));
        }
        Ok(r)
    }

    /// Stream a hub file to a local path (written to .part, then renamed).
    pub async fn download(&self, remote: &str, local: &Path) -> Result<(), String> {
        let r = self.get_file(remote).await?;
        if let Some(d) = local.parent() {
            tokio::fs::create_dir_all(d).await.map_err(|e| e.to_string())?;
        }
        let tmp = local.with_extension("part");
        let mut f = tokio::fs::File::create(&tmp).await.map_err(|e| e.to_string())?;
        let mut st = r.bytes_stream();
        while let Some(chunk) = st.next().await {
            f.write_all(&chunk.map_err(|e| e.to_string())?).await.map_err(|e| e.to_string())?;
        }
        f.flush().await.map_err(|e| e.to_string())?;
        drop(f);
        tokio::fs::rename(&tmp, local).await.map_err(|e| e.to_string())
    }

    /// The engine call as the app makes it: uploads in, the RPC, downloads out.
    pub async fn call(&self, method: &str, mut params: Value, downloads: &Path) -> Result<Value, String> {
        for (m, key) in UPLOADS {
            if *m != method {
                continue;
            }
            match params.get(*key).cloned() {
                Some(Value::String(s)) if Path::new(&s).is_file() => {
                    params[*key] = Value::String(self.upload(Path::new(&s)).await?);
                }
                Some(Value::Array(list)) => {
                    let mut out = vec![];
                    for v in list {
                        match v.as_str() {
                            Some(s) if Path::new(s).is_file() => out.push(Value::String(self.upload(Path::new(s)).await?)),
                            _ => out.push(v),
                        }
                    }
                    params[*key] = Value::Array(out);
                }
                _ => {}
            }
        }
        let want_file = OUTPUT_FILE.iter().find(|(m, _)| *m == method).and_then(|(_, k)| params.get(*k)).and_then(|v| v.as_str()).map(PathBuf::from);
        let want_dir = OUTPUT_DIR.iter().find(|(m, _)| *m == method).map(|(_, k)| {
            params.get(*k).and_then(|v| v.as_str()).map(PathBuf::from).unwrap_or_else(|| downloads.to_path_buf())
        });
        let is_output = want_file.is_some() || want_dir.is_some() || OUTPUT_FILE.iter().any(|(m, _)| *m == method);
        let mut res = self.rpc(method, &params).await?;
        if is_output {
            for key in ["zip", "path"] {
                if let Some(remote) = res.get(key).and_then(|v| v.as_str()).map(String::from) {
                    let name = remote.rsplit(['/', '\\']).next().unwrap_or("export").to_string();
                    let local = match (&want_file, &want_dir) {
                        (Some(f), _) => f.clone(),
                        (None, Some(d)) => d.join(&name),
                        _ => downloads.join(&name),
                    };
                    self.download(&remote, &local).await?;
                    res["hub_path"] = Value::String(remote);
                    res[key] = Value::String(local.to_string_lossy().into());
                }
            }
        }
        Ok(res)
    }

    /// Send one spooled capture (phone / tethered shot kept by the station's capture agent) to the hub:
    /// upload, `scan.capture` with its source (so grading is right), then delete the spool file + note.
    /// A shot already being sent is skipped, so the live event and a resend can't send it twice.
    /// `late`: the shot waited in the spool (hub unreachable), so the hub records when it was really taken
    /// (`captured_at`) and grades it without the hub's current capture session.
    pub async fn forward_capture(&self, meta: &Value, late: bool) -> Result<Value, String> {
        let id = meta.get("id").and_then(|v| v.as_str()).ok_or("spool note without id")?.to_string();
        let path = PathBuf::from(meta.get("path").and_then(|v| v.as_str()).ok_or("spool note without path")?);
        let mut item = meta.get("item_id").and_then(|v| v.as_str()).ok_or("this shot was taken before an item was chosen")?.to_string();
        let source = meta.get("source").and_then(|v| v.as_str()).unwrap_or("camera");
        if item.starts_with("prov-") {
            // a provisional item: send only once the hub has created the real one (sync_provisional)
            let f = path.parent().and_then(|d| prov_file(d, &item)).ok_or("not a provisional item id")?;
            let d: Value = std::fs::read_to_string(&f).ok().and_then(|t| serde_json::from_str(&t).ok())
                .ok_or("waiting: the provisional item is not on the hub yet")?;
            item = d.get("hub_id").and_then(|h| h.as_str()).ok_or("waiting: the provisional item is not on the hub yet")?.to_string();
        }
        let mut p = json!({"id": item, "source": source});
        if late {
            if let Some(t) = meta.get("captured_at").or_else(|| meta.get("created")) {
                p["captured_at"] = t.clone();
            }
        }
        {
            let mut busy = self.sending.lock().await;
            if !busy.insert(id.clone()) {
                return Err("already being sent".into());
            }
        }
        let out = async {
            if !path.is_file() {
                return Err("already sent".to_string());
            }
            let up = self.upload(&path).await;
            self.mark(&up);
            p["path"] = Value::String(up?);
            let res = self.rpc("scan.capture", &p).await?;
            let _ = tokio::fs::remove_file(&path).await;
            if let Some(dir) = path.parent() {
                let _ = tokio::fs::remove_file(dir.join(format!("{id}.json"))).await;
            }
            Ok(res)
        }
        .await;
        self.sending.lock().await.remove(&id);
        out
    }

    /// Everything still waiting in the spool (hub was unreachable), oldest first.
    pub async fn resend_spool(&self, dir: &Path) -> Vec<(Value, Result<Value, String>)> {
        let mut out = vec![];
        for (pid, r) in self.sync_provisional(dir).await {
            if let Err(e) = r {
                out.push((json!({"item_id": pid, "provisional": true}), Err(e)));
            }
        }
        let mut notes: Vec<(String, Value)> = vec![];
        if let Ok(rd) = std::fs::read_dir(dir) {
            for e in rd.flatten() {
                let p = e.path();
                if p.extension().and_then(|x| x.to_str()) == Some("json") {
                    if let Some(v) = std::fs::read_to_string(&p).ok().and_then(|t| serde_json::from_str::<Value>(&t).ok()) {
                        // ids are time-ordered (ns): resend in the order the shots were taken
                        let key = v.get("id").and_then(|c| c.as_str()).unwrap_or("").to_string();
                        notes.push((key, v));
                    }
                }
            }
        }
        notes.sort_by(|a, b| a.0.cmp(&b.0));
        for (_, v) in notes {
            if v.get("purpose").and_then(|p| p.as_str()) == Some("target") || v.get("item_id").map_or(true, |i| i.is_null()) {
                continue;
            }
            let r = self.forward_capture(&v, true).await;
            if r.as_ref().err().map_or(false, |e| e.starts_with("already") || e.starts_with("waiting")) {
                continue;
            }
            let stop = matches!(&r, Err(e) if is_offline(e));
            out.push((v, r));
            if stop {
                break; // the hub went away again: the rest waits, in order
            }
        }
        out
    }

    /// Provisional items (capture-only mode): create each one on the hub, which gives the accession
    /// number; the hub id is written into the item's file, so its shots can then be sent. The hub
    /// answers a repeated request with the same item, so a lost answer never makes two.
    pub async fn sync_provisional(&self, dir: &Path) -> Vec<(String, Result<Value, String>)> {
        let mut files: Vec<PathBuf> = std::fs::read_dir(dir.join("provisional")).map(|d| d.flatten().map(|e| e.path())
            .filter(|p| p.extension().and_then(|x| x.to_str()) == Some("json")).collect()).unwrap_or_default();
        files.sort();
        let mut out = vec![];
        for f in files {
            let Some(mut d) = std::fs::read_to_string(&f).ok().and_then(|t| serde_json::from_str::<Value>(&t).ok()) else { continue };
            if d.get("hub_id").map_or(false, |h| h.is_string()) {
                continue;
            }
            let pid = d.get("id").and_then(|i| i.as_str()).unwrap_or("").to_string();
            let r = self.rpc("item.create", &json!({
                "type": d.get("type"), "title": d.get("title"), "metadata": d.get("metadata"),
                "collection": d.get("collection"), "provisional": {"id": pid, "created": d.get("created")}})).await;
            match r {
                Ok(it) => {
                    d["hub_id"] = it.get("id").cloned().unwrap_or(Value::Null);
                    d["accession"] = it.get("accession").cloned().unwrap_or(Value::Null);
                    let tmp = f.with_extension("json.tmp");
                    let _ = std::fs::write(&tmp, d.to_string()).and_then(|_| std::fs::rename(&tmp, &f));
                    out.push((pid, Ok(it)));
                }
                Err(e) => {
                    let off = is_offline(&e);
                    out.push((pid, Err(e)));
                    if off {
                        break;
                    }
                }
            }
        }
        out
    }

    /// Provisional items whose every shot is on the hub: ask the hub for probable duplicates (the same
    /// item captured twice), then drop the station's file. Returns one report per finished item.
    pub async fn finish_provisional(&self, dir: &Path) -> Vec<Value> {
        let waiting: std::collections::HashSet<String> = std::fs::read_dir(dir).map(|d| d.flatten()
            .filter(|e| e.path().extension().and_then(|x| x.to_str()) == Some("json"))
            .filter_map(|e| std::fs::read_to_string(e.path()).ok().and_then(|t| serde_json::from_str::<Value>(&t).ok()))
            .filter_map(|v| v.get("item_id").and_then(|i| i.as_str()).map(String::from)).collect()).unwrap_or_default();
        let mut out = vec![];
        let files: Vec<PathBuf> = std::fs::read_dir(dir.join("provisional")).map(|d| d.flatten().map(|e| e.path())
            .filter(|p| p.extension().and_then(|x| x.to_str()) == Some("json")).collect()).unwrap_or_default();
        for f in files {
            let Some(d) = std::fs::read_to_string(&f).ok().and_then(|t| serde_json::from_str::<Value>(&t).ok()) else { continue };
            let (Some(pid), Some(hid)) = (d.get("id").and_then(|i| i.as_str()), d.get("hub_id").and_then(|h| h.as_str())) else { continue };
            if waiting.contains(pid) {
                continue;
            }
            let dups = self.rpc("item.duplicates", &json!({"id": hid})).await.unwrap_or(Value::Array(vec![]));
            let _ = std::fs::remove_file(&f);
            out.push(json!({"provisional_id": pid, "item_id": hid, "accession": d.get("accession"),
                            "title": d.get("title"), "duplicates": dups}));
        }
        out
    }

    /// Follow the hub's event stream for ever, re-emitting each event; reconnects with Last-Event-ID.
    pub async fn follow_events<F: Fn(Value) + Send + 'static>(self: Arc<Self>, emit: F) {
        let mut last: u64 = 0;
        loop {
            let s = match self.session().await {
                Ok(s) => s,
                Err(e) => {
                    if is_offline(&e) && self.is_online() {
                        self.online.store(false, std::sync::atomic::Ordering::Relaxed);
                        emit(json!({"event": "hub.disconnected", "data": {"url": self.cfg.url}}));
                    }
                    tokio::time::sleep(Duration::from_secs(5)).await;
                    continue;
                }
            };
            let r = self
                .client
                .get(format!("{}/events?last={last}", self.cfg.url))
                .bearer_auth(&s)
                .header("Last-Event-ID", last.to_string())
                .send()
                .await;
            match r {
                Ok(r) if r.status() == reqwest::StatusCode::UNAUTHORIZED => {
                    *self.session.lock().await = None;
                }
                Ok(r) if r.status().is_success() => {
                    self.online.store(true, std::sync::atomic::Ordering::Relaxed);
                    emit(json!({"event": "hub.connected", "data": {"url": self.cfg.url}}));
                    let mut buf = String::new();
                    let mut st = r.bytes_stream();
                    let mut cur: Option<u64> = None;
                    while let Some(Ok(chunk)) = st.next().await {
                        buf.push_str(&String::from_utf8_lossy(&chunk));
                        while let Some(i) = buf.find('\n') {
                            let line: String = buf.drain(..=i).collect();
                            let line = line.trim_end_matches(['\r', '\n']);
                            if let Some(id) = line.strip_prefix("id: ") {
                                cur = id.parse().ok();
                            } else if let Some(d) = line.strip_prefix("data: ") {
                                if let Ok(v) = serde_json::from_str::<Value>(d) {
                                    emit(v);
                                }
                                if let Some(c) = cur.take() {
                                    last = c;
                                }
                            } else if line.starts_with("event: gap") {
                                emit(json!({"event": "hub.gap", "data": {}}));
                            }
                        }
                    }
                }
                Ok(_) => {}
                Err(_) => self.online.store(false, std::sync::atomic::Ordering::Relaxed),
            }
            emit(json!({"event": "hub.disconnected", "data": {"url": self.cfg.url}}));
            tokio::time::sleep(Duration::from_secs(2)).await;
        }
    }
}

fn err_msg(v: &Value) -> String {
    v.pointer("/error/message").and_then(|m| m.as_str()).unwrap_or("the Lexi Hub refused the request").to_string()
}

fn enc(s: &str) -> String {
    percent_encoding::utf8_percent_encode(s, percent_encoding::NON_ALPHANUMERIC).to_string()
}

#[cfg(test)]
mod tests {
    //! Run against a real hub: LEXI_HUB_TEST_PAIRING=<code> LEXI_HUB_TEST_FILE=<jpg> cargo test hub -- --nocapture
    use super::*;

    #[test]
    fn pairing_codes() {
        let (u, t, f) = parse_pairing(" lexihub:https://10.0.0.5:8443/#abcdefghijklmnopqrstuvwxyz.0123456789ABCDEF ").unwrap();
        assert_eq!((u.as_str(), t.as_str(), f.as_str()), ("https://10.0.0.5:8443", "abcdefghijklmnopqrstuvwxyz", "0123456789abcdef"));
        assert!(parse_pairing("https://x#a.b").is_err());
        assert!(parse_pairing("lexihub:http://10.0.0.5#abcdefghijklmnopqrstuvwxyz.0123456789abcdef").is_err());
        assert!(parse_pairing("lexihub:https://10.0.0.5#short.0123456789abcdef").is_err());
        assert!(parse_pairing("lexihub:https://10.0.0.5#abcdefghijklmnopqrstuvwxyz.0123").is_err());
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn against_a_running_hub() {
        let Ok(code) = std::env::var("LEXI_HUB_TEST_PAIRING") else { return };
        // a forged fingerprint is refused before any token is sent
        let (u, t, _) = parse_pairing(&code).unwrap();
        let forged = format!("lexihub:{u}#{t}.ffffffffffffffff");
        assert!(pair(&forged).await.unwrap_err().contains("does not match"));

        let cfg = pair(&code).await.expect("pair");
        assert!(!cfg.station.is_empty());
        let hub = Arc::new(Hub::new(cfg.clone()).unwrap());
        let info = hub.rpc("hub.info", &json!({})).await.unwrap();
        assert_eq!(info["hub"], true);
        // a client that trusts the normal web roots cannot talk to the hub; the pinned one can
        ensure_crypto();
        let plain = reqwest::Client::builder().build().unwrap();
        assert!(plain.get(format!("{}/hub/info", cfg.url)).send().await.is_err());

        // events stream while an upload + add_files + enhance runs
        let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel();
        tokio::spawn(hub.clone().follow_events(move |v| { let _ = tx.send(v); }));
        let file = std::env::var("LEXI_HUB_TEST_FILE").expect("LEXI_HUB_TEST_FILE");
        let tmp = std::env::temp_dir().join(format!("lexihub-test-{}", std::process::id()));
        let item = hub.rpc("item.create", &json!({"type": "book", "title": "From the Rust client",
            "metadata": {"language": "khm", "rights": "Public domain"}})).await.unwrap();
        let id = item["id"].as_str().unwrap().to_string();
        let it = hub.call("item.add_files", json!({"id": id, "files": [file.clone()]}), &tmp).await.unwrap();
        let page = &it["versions"][0]["pages"][0];
        let want = hex::encode(Sha256::digest(std::fs::read(&file).unwrap()));
        assert_eq!(page["sha256"].as_str().unwrap(), want);
        let (bytes, ct) = hub.fetch(page["path"].as_str().unwrap()).await.unwrap();
        assert_eq!(hex::encode(Sha256::digest(&bytes)), want);
        assert!(ct.starts_with("image/"));
        hub.rpc("jobs.enqueue", &json!({"ids": [id], "steps": ["enhance"]})).await.unwrap();
        let mut done = false;
        let deadline = tokio::time::Instant::now() + Duration::from_secs(120);
        while let Ok(Some(ev)) = tokio::time::timeout_at(deadline, rx.recv()).await {
            if ev["event"] == "job.update" && ev["data"]["status"] == "done" {
                done = true;
                break;
            }
        }
        assert!(done, "no job.update(done) event from the hub");
        // an output lands where the station asked for it, downloaded from the hub
        hub.rpc("qc.settings", &json!({"qc_required": false})).await.unwrap();
        let out = tmp.join("records.mrc");
        let res = hub.call("records.export", json!({"ids": [id], "dest": out.to_string_lossy(), "format": "mrc"}), &tmp).await.unwrap();
        assert_eq!(res["path"].as_str().unwrap(), out.to_string_lossy());
        assert!(std::fs::metadata(&out).unwrap().len() > 100);
        let zip = hub.call("export.run", json!({"ids": [id], "include_pdf": false}), &tmp).await.unwrap();
        assert!(Path::new(zip["zip"].as_str().unwrap()).starts_with(&tmp));
        // spool: two shots the agent kept while "offline" are sent in order, then removed
        let spool = tmp.join("spool");
        std::fs::create_dir_all(&spool).unwrap();
        for (n, (sid, src)) in [("a1", "phone"), ("a2", "tethered")].iter().enumerate() {
            let f = spool.join(format!("{sid}.jpg"));
            std::fs::copy(&file, &f).unwrap();
            let note = json!({"id": sid, "file": format!("{sid}.jpg"), "path": f.to_string_lossy(), "item_id": id,
                              "source": src, "created": format!("2026-11-22T00:00:0{n}+00:00")});
            std::fs::write(spool.join(format!("{sid}.json")), note.to_string()).unwrap();
        }
        let sent = hub.resend_spool(&spool).await;
        assert_eq!(sent.len(), 2, "{sent:?}");
        assert!(sent.iter().all(|(_, r)| r.is_ok()), "{sent:?}");
        assert_eq!(std::fs::read_dir(&spool).unwrap().count(), 0);
        let it = hub.rpc("item.get", &json!({"id": id})).await.unwrap();
        let srcs: Vec<String> = it["versions"][0]["pages"].as_array().unwrap().iter()
            .map(|p| p["extra"]["source"].as_str().unwrap_or("").to_string()).collect();
        assert_eq!(&srcs[srcs.len() - 2..], ["phone", "tethered"]);
        assert!(hub.resend_spool(&spool).await.is_empty());
        // phase 3: a provisional item started while the hub was unreachable, with two USB frames
        let pid = "prov-00000000000000000001-abcdef12";
        std::fs::create_dir_all(spool.join("provisional")).unwrap();
        std::fs::write(spool.join("provisional").join(format!("{pid}.json")), json!({"id": pid, "type": "book",
            "title": "Started offline", "metadata": {"language": "khm", "rights": "Public domain", "title": "Started offline"},
            "created": "2026-11-22T01:00:00+00:00", "hub_id": null}).to_string()).unwrap();
        for (n, sid) in ["b1", "b2"].iter().enumerate() {
            let f = spool.join(format!("{sid}.jpg"));
            std::fs::copy(&file, &f).unwrap();
            std::fs::write(spool.join(format!("{sid}.json")), json!({"id": sid, "file": format!("{sid}.jpg"),
                "path": f.to_string_lossy(), "item_id": pid, "source": "camera",
                "captured_at": format!("2026-11-22T01:0{n}:00+00:00")}).to_string()).unwrap();
        }
        // a shot for a provisional item the hub has not created yet is never sent to a wrong item
        let early = hub.forward_capture(&json!({"id": "b1", "path": spool.join("b1.jpg").to_string_lossy(), "item_id": pid}), true).await;
        assert!(early.unwrap_err().starts_with("waiting"));
        let sent = hub.resend_spool(&spool).await;
        assert_eq!(sent.len(), 2, "{sent:?}");
        assert!(sent.iter().all(|(_, r)| r.is_ok()), "{sent:?}");
        let d: Value = serde_json::from_str(&std::fs::read_to_string(spool.join("provisional").join(format!("{pid}.json"))).unwrap()).unwrap();
        let hid = d["hub_id"].as_str().unwrap().to_string();
        assert!(d["accession"].as_str().unwrap().starts_with("LDS-"));
        let pg = hub.rpc("item.get", &json!({"id": hid})).await.unwrap();
        let pages = pg["versions"][0]["pages"].as_array().unwrap();
        assert_eq!(pages.len(), 2);
        assert_eq!(pages[0]["extra"]["captured_at"], "2026-11-22T01:00:00+00:00");
        let fin = hub.finish_provisional(&spool).await;
        assert_eq!(fin.len(), 1, "{fin:?}");
        assert_eq!(fin[0]["item_id"], hid.as_str());
        assert!(fin[0]["duplicates"].as_array().unwrap().iter().any(|x| x["item_id"] == id.as_str()), "{fin:?}");
        assert_eq!(std::fs::read_dir(spool.join("provisional")).unwrap().count(), 0);
        // v1.20 image cache: a preview from the hub, kept on the station, re-checked with its ETag
        let remote = it["versions"][0]["pages"][0]["path"].as_str().unwrap().to_string();
        let (b, ct, tag) = hub.fetch_cond(&remote, Some(360), None).await.unwrap().unwrap();
        assert_eq!(ct, "image/jpeg");
        assert!(b.len() < std::fs::metadata(&file).unwrap().len() as usize);
        assert!(hub.fetch_cond(&remote, Some(360), tag.as_deref()).await.unwrap().is_none(), "304 expected");
        let cache = tmp.join("img-cache");
        let first = crate::imgcache::get(&cache, &hub, &remote, Some(360)).await.unwrap();
        assert_eq!(first.bytes, b);
        assert_eq!(crate::imgcache::info(&cache)["files"], 1);
        let again = crate::imgcache::get(&cache, &hub, &remote, Some(360)).await.unwrap();
        assert_eq!(again.bytes, b);
        let full = crate::imgcache::get(&cache, &hub, &remote, None).await.unwrap();
        assert_eq!(hex::encode(Sha256::digest(&full.bytes)), want);
        assert_eq!(crate::imgcache::info(&cache)["files"], 2);
        // a stale copy is re-checked (304 keeps it); with the hub away, the cached copy is still shown
        let k = crate::imgcache::key(&hub.cfg.url, &remote, Some(360));
        let meta = cache.join(&k[..2]).join(format!("{k}.json"));
        let mut m: Value = serde_json::from_str(&std::fs::read_to_string(&meta).unwrap()).unwrap();
        m["checked"] = json!(0);
        std::fs::write(&meta, m.to_string()).unwrap();
        assert_eq!(crate::imgcache::get(&cache, &hub, &remote, Some(360)).await.unwrap().bytes, b);
        let away = Hub::new(HubConfig { url: "https://127.0.0.1:9".into(), ..cfg.clone() }).unwrap();
        let ka = crate::imgcache::key(&away.cfg.url, &remote, Some(360));
        std::fs::create_dir_all(cache.join(&ka[..2])).unwrap();
        std::fs::copy(cache.join(&k[..2]).join(format!("{k}.bin")), cache.join(&ka[..2]).join(format!("{ka}.bin"))).unwrap();
        std::fs::write(cache.join(&ka[..2]).join(format!("{ka}.json")), json!({"etag": tag, "content_type": "image/jpeg", "checked": 0}).to_string()).unwrap();
        assert_eq!(crate::imgcache::get(&cache, &away, &remote, Some(360)).await.unwrap().bytes, b);
        assert!(crate::imgcache::get(&cache, &away, "items/never-seen.jpg", Some(360)).await.is_err());
        crate::imgcache::clear(&cache);
        // a hub that cannot be reached: offline, not refused
        let gone = Hub::new(HubConfig { url: "https://127.0.0.1:9".into(), ..cfg.clone() }).unwrap();
        let e = gone.rpc("item.list", &json!({})).await.unwrap_err();
        assert!(is_offline(&e), "{e}");
        assert!(!gone.is_online());
        assert!(!is_offline("item LDS-2026-000001 is being edited at Scan PC 2"));
        println!("hub client OK: {} → {}", cfg.station, zip["zip"]);
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
