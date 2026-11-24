//! Automatic updates: from the Lexi Hub first (stations without internet), then from R2.
//!
//! A paired station asks its hub (`<hub>/updates/<app>/latest.json`, `Authorization: Station <token>`)
//! through the same pinned TLS as every hub call; the hub serves its copy of the release
//! (engine/lexi_engine/update_mirror.py). The signature in that manifest is the release's own, and the
//! updater checks it against `plugins.updater.pubkey` exactly as for R2 — the hub cannot change an
//! installer. If the hub has nothing newer (or is unreachable), the station asks R2 as before.
use crate::hub::HubConfig;
use serde_json::{json, Value};
use std::sync::Mutex;
use tauri::{Emitter, Manager};
use tauri_plugin_updater::{Update, UpdaterExt};

#[derive(Default)]
pub struct Pending {
    update: Mutex<Option<Update>>,
    bytes: Mutex<Option<Vec<u8>>>,
}

/// The app id is the first path segment of the configured R2 endpoint
/// (`https://updates.lexicoretech.com/<app>/latest.json`), so each edition asks for its own updates.
pub fn app_id(endpoint: &str) -> Option<String> {
    let url = url::Url::parse(endpoint).ok()?;
    let first = url.path_segments()?.next()?.to_string();
    (!first.is_empty() && first != "latest.json").then_some(first)
}

pub fn hub_endpoint(hub_url: &str, app: &str) -> String {
    format!("{}/updates/{}/latest.json", hub_url.trim_end_matches('/'), app)
}

fn configured_endpoint(app: &tauri::AppHandle) -> Option<String> {
    app.config().plugins.0.get("updater")?.get("endpoints")?.get(0)?.as_str().map(str::to_string)
}

async fn from_hub(app: &tauri::AppHandle, cfg: &HubConfig) -> Result<Option<Update>, String> {
    let id = configured_endpoint(app).and_then(|e| app_id(&e)).ok_or("no update endpoint configured")?;
    let ca = reqwest::Certificate::from_pem(cfg.ca_pem.as_bytes()).map_err(|e| e.to_string())?;
    crate::hub::ensure_crypto();
    let endpoint = url::Url::parse(&hub_endpoint(&cfg.url, &id)).map_err(|e| e.to_string())?;
    app.updater_builder()
        .endpoints(vec![endpoint])
        .map_err(|e| e.to_string())?
        .header("Authorization", format!("Station {}", cfg.token))
        .map_err(|e| e.to_string())?
        .configure_client(move |b| b.tls_certs_only([ca.clone()]))
        .timeout(std::time::Duration::from_secs(600))
        .build()
        .map_err(|e| e.to_string())?
        .check()
        .await
        .map_err(|e| e.to_string())
}

/// Check the hub (if paired), then R2. Returns {version, notes, source} or null.
#[tauri::command]
pub async fn update_check(app: tauri::AppHandle) -> Result<Value, String> {
    let pending = app.state::<Pending>();
    if let Some(u) = pending.update.lock().unwrap().as_ref() {
        return Ok(json!({"version": u.version, "notes": u.body, "source": "pending"}));
    }
    let mut found: Option<(Update, &str)> = None;
    if let Some(cfg) = crate::hub_config(&crate::load_settings(app.clone())) {
        if let Ok(Some(u)) = from_hub(&app, &cfg).await {
            found = Some((u, "hub"));
        }
    }
    if found.is_none() {
        let u = app.updater().map_err(|e| e.to_string())?.check().await.map_err(|e| e.to_string())?;
        found = u.map(|u| (u, "internet"));
    }
    Ok(match found {
        Some((u, source)) => {
            let out = json!({"version": u.version, "notes": u.body, "source": source});
            *pending.update.lock().unwrap() = Some(u);
            out
        }
        None => Value::Null,
    })
}

/// Download in the background; progress as `update://progress` {got, total}.
#[tauri::command]
pub async fn update_download(app: tauri::AppHandle) -> Result<(), String> {
    let u = app.state::<Pending>().update.lock().unwrap().clone().ok_or("no update to download")?;
    let (mut got, emitter) = (0u64, app.clone());
    let bytes = u
        .download(
            move |chunk, total| {
                got += chunk as u64;
                let _ = emitter.emit("update://progress", json!({"got": got, "total": total}));
            },
            || {},
        )
        .await
        .map_err(|e| {
            *app.state::<Pending>().update.lock().unwrap() = None;   // try again at the next check
            e.to_string()
        })?;
    *app.state::<Pending>().bytes.lock().unwrap() = Some(bytes);
    Ok(())
}

/// Install what was downloaded (the signature was checked during download).
#[tauri::command]
pub fn update_install(app: tauri::AppHandle) -> Result<(), String> {
    let p = app.state::<Pending>();
    let u = p.update.lock().unwrap().take().ok_or("no update downloaded")?;
    let bytes = p.bytes.lock().unwrap().take().ok_or("no update downloaded")?;
    u.install(bytes).map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn app_id_and_hub_endpoint() {
        assert_eq!(app_id("https://updates.lexicoretech.com/lexi-digital-scan/latest.json").as_deref(), Some("lexi-digital-scan"));
        assert_eq!(app_id("https://updates.lexicoretech.com/lexi-digital-scan-3d/latest.json").as_deref(), Some("lexi-digital-scan-3d"));
        assert_eq!(app_id("https://example.com/latest.json"), None);
        assert_eq!(hub_endpoint("https://10.10.0.5:8443/", "lexi-digital-scan"), "https://10.10.0.5:8443/updates/lexi-digital-scan/latest.json");
    }
}
