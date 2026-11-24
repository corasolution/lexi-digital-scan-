mod engine;
mod hub;
mod imgcache;
mod updates;

use engine::Engine;
use hub::{Hub, HubConfig};
use serde_json::Value;
use std::path::PathBuf;
use std::sync::Mutex;
use tauri::{Manager, State};

#[derive(Default)]
struct AppState {
    engine: Mutex<Option<std::sync::Arc<Engine>>>,
    /// Paired with a Lexi Hub: every engine call goes there instead of the local sidecar.
    hub: Mutex<Option<std::sync::Arc<Hub>>>,
    hub_events: Mutex<Option<tauri::async_runtime::JoinHandle<()>>>,
}

fn settings_path(app: &tauri::AppHandle) -> PathBuf {
    app.path().app_config_dir().unwrap_or_default().join("settings.json")
}

/// Secrets never go into settings.json when the OS keychain works (Windows Credential
/// Manager, macOS Keychain, Linux Secret Service). If it doesn't (headless Linux), they fall
/// back to the file and settings report `secretsInKeychain: false` so the UI can say so.
const SECRET_KEYS: [&str; 3] = ["geminiApiKey", "elibraryToken", "hubToken"];
const KEYCHAIN_SERVICE: &str = "com.lexicoretech.digitalscan";

fn keychain_get(key: &str) -> Option<String> {
    keyring::Entry::new(KEYCHAIN_SERVICE, key).ok()?.get_password().ok()
}

fn keychain_set(key: &str, value: &str) -> bool {
    match keyring::Entry::new(KEYCHAIN_SERVICE, key) {
        Ok(e) if value.is_empty() => e.delete_credential().is_ok() || true,
        Ok(e) => e.set_password(value).is_ok(),
        Err(_) => false,
    }
}

pub(crate) fn load_settings(app: tauri::AppHandle) -> Value {
    settings_load(app)
}

#[tauri::command]
fn settings_load(app: tauri::AppHandle) -> Value {
    let p = settings_path(&app);
    let mut v: Value = std::fs::read_to_string(&p)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_else(|| serde_json::json!({}));
    if v.get("archiveRoot").and_then(|r| r.as_str()).unwrap_or("").is_empty() {
        let docs = app.path().document_dir().unwrap_or_default();
        v["archiveRoot"] = Value::String(docs.join("Lexi Digital Scan Archive").to_string_lossy().into());
    }
    if v.get("secretsInKeychain").and_then(|b| b.as_bool()).unwrap_or(false) {
        for k in SECRET_KEYS {
            if let Some(s) = keychain_get(k) {
                v[k] = Value::String(s);
            }
        }
    }
    v
}

#[tauri::command]
fn settings_save(app: tauri::AppHandle, settings: Value) -> Result<(), String> {
    let p = settings_path(&app);
    std::fs::create_dir_all(p.parent().unwrap()).map_err(|e| e.to_string())?;
    let mut on_disk = settings.clone();
    let mut all_ok = true;
    for k in SECRET_KEYS {
        let val = settings.get(k).and_then(|s| s.as_str()).unwrap_or("");
        if keychain_set(k, val) {
            on_disk[k] = Value::String(String::new());
        } else {
            all_ok = false;
        }
    }
    if !all_ok {
        // keychain unavailable: keep secrets in the (user-only) settings file instead
        on_disk = settings.clone();
    }
    on_disk["secretsInKeychain"] = Value::Bool(all_ok);
    std::fs::write(&p, serde_json::to_string_pretty(&on_disk).unwrap()).map_err(|e| e.to_string())
}

fn ensure_engine(app: &tauri::AppHandle, state: &State<AppState>) -> Result<std::sync::Arc<Engine>, String> {
    let mut guard = state.engine.lock().unwrap();
    if let Some(e) = guard.as_ref() {
        return Ok(e.clone());
    }
    let settings = settings_load(app.clone());
    let mut env = tesseract_env(app);
    if let Some(k) = settings.get("geminiApiKey").and_then(|k| k.as_str()) {
        if !k.is_empty() {
            env.push(("LEXI_GEMINI_KEY".to_string(), k.to_string()));
        }
    }
    let e = std::sync::Arc::new(Engine::spawn(app.clone(), env)?);
    *guard = Some(e.clone());
    Ok(e)
}

/// Bundled OCR: `resources/tesseract/{bin,tessdata}` staged by scripts/fetch-tesseract.*.
/// Models live in a user-writable folder (app data) so staff can install better ones;
/// the bundled tessdata only seeds it on first run.
fn tesseract_env(app: &tauri::AppHandle) -> Vec<(String, String)> {
    let mut env = vec![];
    let data = app.path().app_data_dir().unwrap_or_default().join("tessdata");
    env.push(("LEXI_TESSDATA".into(), data.to_string_lossy().into()));
    if let Ok(res) = app.path().resource_dir() {
        let root = res.join("resources").join("tesseract");
        let exe = root.join("bin").join(if cfg!(windows) { "tesseract.exe" } else { "tesseract" });
        if exe.exists() {
            env.push(("LEXI_TESSERACT".into(), exe.to_string_lossy().into()));
        }
        // macOS: Apple Object Capture helper (native/objcap) bundled next to the engine
        if let Ok(exe) = std::env::current_exe() {
            let objcap = exe.parent().map(|d| d.join("lexi-objcap"));
            if let Some(p) = objcap.filter(|p| p.exists()) {
                env.push(("LEXI_OBJCAP".into(), p.to_string_lossy().into()));
            }
        }
        let seed = root.join("tessdata");
        if seed.is_dir() {
            env.push(("LEXI_TESSDATA_SEED".into(), seed.to_string_lossy().into()));
        }
        env.extend(siegfried_env(&res.join("resources").join("siegfried")));
    }
    env
}

/// Bundled Siegfried (PRONOM format IDs, v1.25): `resources/siegfried/{sf[.exe], home/default.sig}`,
/// staged by scripts/fetch-siegfried.*. Missing → the engine falls back to its signature check.
pub(crate) fn siegfried_env(dir: &std::path::Path) -> Vec<(String, String)> {
    let mut env = vec![];
    let exe = dir.join(if cfg!(windows) { "sf.exe" } else { "sf" });
    if exe.is_file() {
        env.push(("LEXI_SF".into(), exe.to_string_lossy().into()));
        let home = dir.join("home");
        if home.join("default.sig").is_file() {
            env.push(("LEXI_SF_HOME".into(), home.to_string_lossy().into()));
        }
    }
    env
}

pub(crate) fn hub_config(settings: &Value) -> Option<HubConfig> {
    let g = |k: &str| settings.get(k).and_then(|v| v.as_str()).unwrap_or("").to_string();
    let url = g("hubUrl");
    if url.is_empty() || g("hubToken").is_empty() || g("hubCaPem").is_empty() {
        return None;
    }
    Some(HubConfig { url, token: g("hubToken"), ca_pem: g("hubCaPem"), station: g("hubStation") })
}

/// The hub client when this station is paired (built once; starts following the hub's events).
fn ensure_hub(app: &tauri::AppHandle, state: &State<AppState>) -> Result<Option<std::sync::Arc<Hub>>, String> {
    let mut guard = state.hub.lock().unwrap();
    if let Some(h) = guard.as_ref() {
        return Ok(Some(h.clone()));
    }
    let Some(cfg) = hub_config(&settings_load(app.clone())) else { return Ok(None) };
    let h = std::sync::Arc::new(Hub::new(cfg)?);
    let emitter = app.clone();
    let task = tauri::async_runtime::spawn(h.clone().follow_events(move |v| {
        use tauri::Emitter;
        let _ = emitter.emit("engine://event", v);
    }));
    if let Some(old) = state.hub_events.lock().unwrap().replace(task) {
        old.abort();
    }
    *guard = Some(h.clone());
    Ok(Some(h))
}

/// Images from the hub kept on this station (imgcache.rs).
fn image_cache_dir(app: &tauri::AppHandle) -> PathBuf {
    app.path().app_cache_dir().unwrap_or_else(|_| std::env::temp_dir()).join("hub-images")
}

/// The capture agent's spool: phone / tethered shots wait here until the hub has them.
fn spool_dir(app: &tauri::AppHandle) -> PathBuf {
    app.path().app_data_dir().unwrap_or_else(|_| std::env::temp_dir()).join("capture-spool")
}

/// This station's own engine as a capture agent (no archive): phone link + tethered camera.
async fn agent(app: &tauri::AppHandle, state: &State<'_, AppState>) -> Result<std::sync::Arc<Engine>, String> {
    let e = ensure_engine(app, state)?;
    e.call("agent.start", serde_json::json!({ "spool": spool_dir(app).to_string_lossy() })).await?;
    Ok(e)
}

/// Shots and notes waiting in the spool (not sent to the hub yet).
fn spool_pending(app: &tauri::AppHandle) -> usize {
    std::fs::read_dir(spool_dir(app)).map(|d| d.flatten()
        .filter(|e| e.path().extension().and_then(|x| x.to_str()) == Some("json")).count()).unwrap_or(0)
}

fn is_prov(params: &Value) -> Option<String> {
    params.get("id").and_then(|v| v.as_str()).filter(|s| s.starts_with("prov-")).map(String::from)
}

/// Hub mode, capture methods (phase 1b) and capture-only mode (phase 3): run on this station, send
/// the shots to the hub — or keep them, with provisional items, while the hub is unreachable.
async fn hub_capture_call(app: &tauri::AppHandle, state: &State<'_, AppState>, h: &Hub, method: &str, mut params: Value)
    -> Result<Option<Value>, String> {
    let prov = is_prov(&params);
    match method {
        "hub.state" => {
            let prov_n = std::fs::read_dir(spool_dir(app).join("provisional")).map(|d| d.flatten()
                .filter(|e| e.path().extension().and_then(|x| x.to_str()) == Some("json")).count()).unwrap_or(0);
            Ok(Some(serde_json::json!({ "online": h.is_online(), "pending": spool_pending(app), "provisional": prov_n })))
        }
        "hub.image_cache" => Ok(Some(imgcache::info(&image_cache_dir(app)))),
        "hub.image_cache_clear" => {
            imgcache::clear(&image_cache_dir(app));
            Ok(Some(imgcache::info(&image_cache_dir(app))))
        }
        "agent.provisional_list" | "agent.provisional_get" | "agent.provisional_update" => {
            Ok(Some(agent(app, state).await?.call(method, params).await?))
        }
        "item.create" => {
            if h.is_online() {
                match h.call(method, params.clone(), &downloads_dir(app)).await {
                    Err(e) if hub::is_offline(&e) => {}
                    r => return r.map(Some),
                }
            }
            // the hub is unreachable: a provisional item (no accession yet), created on the hub later
            Ok(Some(agent(app, state).await?.call("agent.provisional_create", params).await?))
        }
        "item.get" if prov.is_some() => Ok(Some(agent(app, state).await?.call("agent.provisional_get", params).await?)),
        "metadata.set" if prov.is_some() => {
            let p = serde_json::json!({ "id": prov, "metadata": params.get("metadata"),
                                         "title": params.pointer("/metadata/title") });
            Ok(Some(agent(app, state).await?.call("agent.provisional_update", p).await?))
        }
        "item.lease" if prov.is_some() => Ok(Some(serde_json::json!({ "hub": false, "mine": true, "holder": null }))),
        "item.release" if prov.is_some() => Ok(Some(serde_json::json!({ "released": true }))),
        "scan.capture" if params.get("image_b64").is_some() => {
            // USB-camera frame (phase 3): spooled first, so a dropped hub loses nothing
            let a = agent(app, state).await?;
            let meta = a.call("agent.keep_frame", serde_json::json!({ "item_id": params.get("id"), "image_b64": params.get("image_b64") })).await?;
            let queued = |app: &tauri::AppHandle, why: &str| {
                use tauri::Emitter;
                let n = spool_pending(app);
                let _ = app.emit("engine://event", serde_json::json!({"event": "hub.capture_pending", "data": {"pending": n, "message": why}}));
                serde_json::json!({ "queued": true, "pending": n, "seq": null, "path": meta.get("path") })
            };
            if prov.is_some() {
                return Ok(Some(queued(app, "")));
            }
            match h.forward_capture(&meta, false).await {
                Ok(r) => Ok(Some(r)),
                Err(e) if hub::is_offline(&e) => Ok(Some(queued(app, &e))),
                Err(e) => {
                    // the hub refused this frame (lease, permission, …): it must not be resent later
                    if let Some(pth) = meta.get("path").and_then(|p| p.as_str()) {
                        let _ = std::fs::remove_file(pth);
                    }
                    if let Some(id) = meta.get("id").and_then(|i| i.as_str()) {
                        let _ = std::fs::remove_file(spool_dir(app).join(format!("{id}.json")));
                    }
                    Err(e)
                }
            }
        }
        "session.login" => {
            let r = h.call(method, params, &downloads_dir(app)).await?;
            spawn_sync(app.clone()); // shots that waited for a signed-in operator go now
            Ok(Some(r))
        }
        "phone.start" | "phone.bind" => {
            if let Some(id) = params.get("id").and_then(|v| v.as_str()).map(String::from) {
                let got = if id.starts_with("prov-") {
                    agent(app, state).await?.call("agent.provisional_get", serde_json::json!({ "id": id })).await
                } else {
                    h.rpc("item.get", &serde_json::json!({ "id": id })).await
                };
                if let Ok(it) = got {
                    let title = it.get("title").and_then(|t| t.as_str()).filter(|t| !t.is_empty())
                        .or_else(|| it.get("accession").and_then(|t| t.as_str())).unwrap_or("").to_string();
                    let pages = it.pointer("/versions/0/pages").and_then(|p| p.as_array()).map_or(0, |a| a.len());
                    params["title"] = Value::String(title);
                    params["pages"] = Value::from(pages);
                }
            }
            Ok(Some(agent(app, state).await?.call(method, params).await?))
        }
        "phone.stop" | "tether.status" | "tether.frame" => Ok(Some(agent(app, state).await?.call(method, params).await?)),
        "tether.capture" => {
            let a = agent(app, state).await?;
            let meta = a.call("agent.tether_shoot", serde_json::json!({ "item_id": params.get("id") })).await?;
            let mut res = match h.forward_capture(&meta, false).await {
                Ok(r) => r,
                Err(e) if hub::is_offline(&e) || e.starts_with("waiting") => {
                    serde_json::json!({ "queued": true, "pending": spool_pending(app), "seq": null })
                }
                Err(e) => return Err(e),
            };
            res["files_from_camera"] = meta.get("files_from_camera").cloned().unwrap_or(Value::Null);
            res["kept"] = meta.get("kept").cloned().unwrap_or(Value::Null);
            Ok(Some(res))
        }
        "tether.target" => {
            let a = agent(app, state).await?;
            let meta = a.call("agent.tether_shoot", serde_json::json!({ "purpose": "target" })).await?;
            let path = PathBuf::from(meta.get("path").and_then(|p| p.as_str()).unwrap_or(""));
            let res = async {
                let up = h.upload(&path).await?;
                let mut p = serde_json::json!({ "id": params.get("session"), "path": up });
                for k in ["chart", "reference_lab", "reference_cgats"] {
                    if let Some(v) = params.get(k) {
                        p[k] = v.clone();
                    }
                }
                h.rpc("session.target", &p).await
            }
            .await;
            let _ = std::fs::remove_file(&path);
            if let Some(id) = meta.get("id").and_then(|i| i.as_str()) {
                let _ = std::fs::remove_file(spool_dir(app).join(format!("{id}.json")));
            }
            Ok(Some(res?))
        }
        _ if !h.is_online() && method.starts_with("engine.") => Ok(Some(ensure_engine(app, state)?.call(method, params).await?)),
        _ => Ok(None),
    }
}

/// Send everything that waited (provisional items first), then report finished provisional items.
fn spawn_sync(app: tauri::AppHandle) {
    use tauri::Emitter;
    tauri::async_runtime::spawn(async move {
        let state = app.state::<AppState>();
        let Some(h) = ensure_hub(&app, &state).ok().flatten() else { return };
        let dir = spool_dir(&app);
        let sent = h.resend_spool(&dir).await;
        let mut failed = None;
        for (meta, r) in sent {
            match r {
                Ok(res) => {
                    let _ = app.emit("engine://event", serde_json::json!({"event": "hub.capture_sent", "data": {
                        "item_id": res.get("item_id").or(meta.get("item_id")), "seq": res.get("seq")}}));
                }
                Err(e) => failed = Some(e),
            }
        }
        for rep in h.finish_provisional(&dir).await {
            let _ = app.emit("engine://event", serde_json::json!({"event": "hub.provisional_synced", "data": rep}));
        }
        let n = spool_pending(&app);
        let _ = app.emit("engine://event", serde_json::json!({"event": "hub.capture_pending",
            "data": {"pending": n, "message": failed.unwrap_or_default()}}));
    });
}

/// Hub mode: a phone shot arrived at the agent → send it; the hub coming back → send what waited.
fn on_engine_event(app: &tauri::AppHandle, payload: &str) {
    use tauri::Emitter;
    let Ok(v) = serde_json::from_str::<Value>(payload) else { return };
    let kind = v.get("event").and_then(|e| e.as_str()).unwrap_or("").to_string();
    if kind == "hub.connected" {
        return spawn_sync(app.clone());
    }
    if kind != "agent.capture" {
        return;
    }
    let app = app.clone();
    tauri::async_runtime::spawn(async move {
        let state = app.state::<AppState>();
        let Some(h) = ensure_hub(&app, &state).ok().flatten() else { return };
        let data = v.get("data").cloned().unwrap_or(Value::Null);
        match h.forward_capture(&data, false).await {
            Ok(res) => {
                let _ = app.emit("engine://event", serde_json::json!({"event": "phone.capture", "data": {
                    "item_id": data.get("item_id"), "seq": res.get("seq"), "path": res.get("path"),
                    "thumb": data.get("thumb")}}));
            }
            Err(e) if e.starts_with("already") => {}
            Err(e) => {
                let n = spool_pending(&app);
                let _ = app.emit("engine://event", serde_json::json!({"event": "hub.capture_pending",
                    "data": {"pending": n, "message": if e.starts_with("waiting") { String::new() } else { e }}}));
                // a provisional item's shot: shown at once from the spool
                let _ = app.emit("engine://event", serde_json::json!({"event": "phone.capture", "data": {
                    "item_id": data.get("item_id"), "seq": null, "path": data.get("path"), "thumb": data.get("thumb"), "queued": true}}));
            }
        }
    });
}

fn downloads_dir(app: &tauri::AppHandle) -> PathBuf {
    app.path().download_dir().unwrap_or_else(|_| std::env::temp_dir()).join("Lexi Digital Scan")
}

/// Generic pass-through: the React app calls every engine method through this.
#[tauri::command]
async fn engine_call(
    app: tauri::AppHandle,
    state: State<'_, AppState>,
    method: String,
    params: Option<Value>,
) -> Result<Value, String> {
    let params = params.unwrap_or(Value::Object(Default::default()));
    if let Some(h) = ensure_hub(&app, &state)? {
        if let Some(r) = hub_capture_call(&app, &state, &h, &method, params.clone()).await? {
            return Ok(r);
        }
        return h.call(&method, params, &downloads_dir(&app)).await;
    }
    let e = ensure_engine(&app, &state)?;
    e.call(&method, params).await
}

/// Pair this station with a Lexi Hub (the code comes from the hub admin): checks the hub's
/// certificate against the code, proves the token, saves the connection.
#[tauri::command]
async fn hub_pair(app: tauri::AppHandle, state: State<'_, AppState>, pairing: String) -> Result<Value, String> {
    let cfg = hub::pair(&pairing).await?;
    let mut s = settings_load(app.clone());
    if s.get("hubUrl").and_then(|v| v.as_str()).unwrap_or("").is_empty() {
        // not paired yet: remember this station's own archive folder, restored on disconnect
        s["localArchiveRoot"] = s.get("archiveRoot").cloned().unwrap_or(Value::String(String::new()));
    }
    s["hubToken"] = Value::String(cfg.token.clone());
    s["hubCaPem"] = Value::String(cfg.ca_pem.clone());
    s["hubStation"] = Value::String(cfg.station.clone());
    s["hubUrl"] = Value::String(cfg.url.clone());
    s["archiveRoot"] = Value::String(cfg.url.clone());
    settings_save(app.clone(), s)?;
    hub_reset(&state);
    if let Some(e) = state.engine.lock().unwrap().take() {
        e.kill(); // the local engine is not used while paired
    }
    Ok(serde_json::json!({ "url": cfg.url, "station": cfg.station }))
}

/// Back to a local archive on this computer.
#[tauri::command]
fn hub_disconnect(app: tauri::AppHandle, state: State<'_, AppState>) -> Result<(), String> {
    let mut s = settings_load(app.clone());
    for k in ["hubUrl", "hubToken", "hubCaPem", "hubStation"] {
        s[k] = Value::String(String::new());
    }
    s["archiveRoot"] = s.get("localArchiveRoot").cloned().unwrap_or(Value::String(String::new()));
    settings_save(app.clone(), s)?;
    hub_reset(&state);
    imgcache::clear(&image_cache_dir(&app)); // the hub's images don't stay on an unpaired PC
    Ok(())
}

fn hub_reset(state: &State<AppState>) {
    *state.hub.lock().unwrap() = None;
    if let Some(t) = state.hub_events.lock().unwrap().take() {
        t.abort();
    }
}

/// Fetch a file from the hub's archive into Downloads (e.g. "Show PDF"); returns the local path.
#[tauri::command]
async fn hub_download(app: tauri::AppHandle, state: State<'_, AppState>, path: String) -> Result<String, String> {
    let h = ensure_hub(&app, &state)?.ok_or("not connected to a Lexi Hub")?;
    let name = path.rsplit(['/', '\\']).next().unwrap_or("file").to_string();
    let local = downloads_dir(&app).join(name);
    h.download(&path, &local).await?;
    Ok(local.to_string_lossy().into())
}

/// Opens the archive and lets the webview load its image files via the asset protocol.
#[tauri::command]
async fn archive_open(app: tauri::AppHandle, state: State<'_, AppState>, root: String, force: Option<bool>) -> Result<Value, String> {
    if let Some(h) = ensure_hub(&app, &state)? {
        return match h.call("archive.open", serde_json::json!({}), &downloads_dir(&app)).await {
            // the hub is unreachable: the app opens in capture-only mode (phase 3)
            Err(e) if hub::is_offline(&e) => {
                let _ = agent(&app, &state).await;
                Ok(serde_json::json!({ "hub": true, "offline": true, "root": h.cfg.url, "error": e }))
            }
            r => r,
        };
    }
    std::fs::create_dir_all(&root).map_err(|e| e.to_string())?;
    app.asset_protocol_scope().allow_directory(&root, true).map_err(|e| e.to_string())?;
    let e = ensure_engine(&app, &state)?;
    e.call("archive.open", serde_json::json!({ "root": root, "force": force.unwrap_or(false) })).await
}

/// Restart the engine (e.g. after the API key changes in Settings).
#[tauri::command]
fn engine_restart(state: State<'_, AppState>) {
    if let Some(e) = state.engine.lock().unwrap().take() {
        e.kill();
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
/// Same folder as the engine's crash reports (lexi_engine/crash.py): sent only if the admin opts in.
fn crash_dir() -> Option<std::path::PathBuf> {
    if let Ok(d) = std::env::var("LEXI_SECRETS_DIR") {
        return Some(std::path::PathBuf::from(d).join("crash-reports"));
    }
    #[cfg(target_os = "windows")]
    let base = std::env::var("APPDATA").ok().map(|a| std::path::PathBuf::from(a).join("Lexi Digital Scan"));
    #[cfg(target_os = "macos")]
    let base = std::env::var("HOME").ok().map(|h| std::path::PathBuf::from(h).join("Library/Application Support/Lexi Digital Scan"));
    #[cfg(all(unix, not(target_os = "macos")))]
    let base = std::env::var("XDG_CONFIG_HOME").ok().map(std::path::PathBuf::from)
        .or_else(|| std::env::var("HOME").ok().map(|h| std::path::PathBuf::from(h).join(".config")))
        .map(|c| c.join("lexi-digital-scan"));
    base.map(|b| b.join("crash-reports"))
}

fn install_panic_hook() {
    let prev = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        if let Some(dir) = crash_dir() {
            let _ = std::fs::create_dir_all(&dir);
            let at = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0);
            let msg = info.payload().downcast_ref::<&str>().map(|s| s.to_string())
                .or_else(|| info.payload().downcast_ref::<String>().cloned()).unwrap_or_default();
            // no paths, no user data: the message is cut at the first path-like token
            let msg: String = msg.split(|c| c == '/' || c == '\\').next().unwrap_or("").chars().take(300).collect();
            let loc = info.location().map(|l| format!("{}:{}", l.file().rsplit(['/', '\\']).next().unwrap_or(""), l.line()));
            let rep = serde_json::json!({
                "schema": "lexi-scan/crash@1", "kind": "app", "at_unix": at,
                "app_version": env!("CARGO_PKG_VERSION"), "os": std::env::consts::OS, "machine": std::env::consts::ARCH,
                "exception": "rust panic", "message": msg, "frames": [{"module": loc, "line": null, "function": null}],
            });
            let _ = std::fs::write(dir.join(format!("app-{at}.json")), rep.to_string());
        }
        prev(info);
    }));
}

pub fn run() {
    install_panic_hook();
    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_process::init())
        .manage(AppState::default())
        .manage(updates::Pending::default())
        .setup(|app| {
            use tauri::Listener;
            let handle = app.handle().clone();
            app.listen("engine://event", move |ev| on_engine_event(&handle, ev.payload()));
            Ok(())
        })
        // images of a hub archive: lexihub://localhost/<encoded hub path> (http://lexihub.localhost on Windows)
        .register_asynchronous_uri_scheme_protocol("lexihub", |ctx, request, responder| {
            let app = ctx.app_handle().clone();
            let path = percent_encoding::percent_decode_str(request.uri().path().trim_start_matches('/'))
                .decode_utf8_lossy()
                .to_string();
            tauri::async_runtime::spawn(async move {
                let state = app.state::<AppState>();
                // shots still waiting in this station's spool (capture-only mode) are shown from disk
                let spool = std::fs::canonicalize(spool_dir(&app)).ok();
                // the URI path lost its leading "/" (absolute Unix paths); Windows paths start with a drive
                let local = [path.clone(), format!("/{path}")].iter().find_map(|c| std::fs::canonicalize(c).ok())
                    .filter(|p| spool.as_ref().map_or(false, |s| p.starts_with(s)));
                if let Some(p) = local {
                    let ct = match p.extension().and_then(|e| e.to_str()).unwrap_or("").to_ascii_lowercase().as_str() {
                        "png" => "image/png",
                        "webp" => "image/webp",
                        _ => "image/jpeg",
                    };
                    let resp = match std::fs::read(&p) {
                        Ok(b) => tauri::http::Response::builder().header(tauri::http::header::CONTENT_TYPE, ct).body(b),
                        Err(e) => tauri::http::Response::builder().status(404).body(e.to_string().into_bytes()),
                    };
                    return responder.respond(resp.unwrap_or_else(|_| tauri::http::Response::new(Vec::new())));
                }
                let hub = ensure_hub(&app, &state).ok().flatten();
                // ?w=360 → the hub's preview of that size (thumbUrl in engine.ts)
                let w = request.uri().query().and_then(|q| q.split('&').find_map(|kv| kv.strip_prefix("w=")))
                    .and_then(|v| v.parse::<u32>().ok());
                let cache = image_cache_dir(&app);
                let resp = match hub {
                    Some(h) => match imgcache::get(&cache, &h, &path, w).await.map(|i| (i.bytes, i.content_type)) {
                        Ok((bytes, ct)) => tauri::http::Response::builder()
                            .header(tauri::http::header::CONTENT_TYPE, ct)
                            .body(bytes),
                        Err(e) => tauri::http::Response::builder().status(404).body(e.into_bytes()),
                    },
                    None => tauri::http::Response::builder().status(503).body(b"not connected to a Lexi Hub".to_vec()),
                };
                responder.respond(resp.unwrap_or_else(|_| tauri::http::Response::new(Vec::new())));
            });
        })
        .invoke_handler(tauri::generate_handler![
            engine_call,
            archive_open,
            engine_restart,
            settings_load,
            settings_save,
            hub_pair,
            hub_disconnect,
            hub_download,
            updates::update_check,
            updates::update_download,
            updates::update_install
        ])
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::Destroyed = event {
                let state = window.state::<AppState>();
                let taken = state.engine.lock().unwrap().take();
                if let Some(e) = taken {
                    e.kill();
                }
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running Lexi Digital Scan");
}

#[cfg(test)]
mod siegfried_tests {
    #[test]
    fn bundled_siegfried_env() {
        let d = std::env::temp_dir().join(format!("lexi-sf-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(d.join("home")).unwrap();
        assert!(super::siegfried_env(&d).is_empty(), "nothing staged → no env");
        let exe = d.join(if cfg!(windows) { "sf.exe" } else { "sf" });
        std::fs::write(&exe, b"x").unwrap();
        let env = super::siegfried_env(&d);
        assert_eq!(env.len(), 1, "binary without a signature file → LEXI_SF only");
        std::fs::write(d.join("home").join("default.sig"), b"x").unwrap();
        let env = super::siegfried_env(&d);
        assert_eq!(env[0].0, "LEXI_SF");
        assert_eq!(env[1], ("LEXI_SF_HOME".to_string(), d.join("home").to_string_lossy().to_string()));
        let _ = std::fs::remove_dir_all(&d);
    }
}
