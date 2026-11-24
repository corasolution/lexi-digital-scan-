//! Bridge to the Python `lexi-engine` process (JSON-RPC over stdio).
//!
//! - Dev: runs `python3 -m lexi_engine serve` in `../engine` (override with LEXI_ENGINE_CMD
//!   and LEXI_ENGINE_CWD).
//! - Release: runs the PyInstaller sidecar `lexi-engine` that Tauri bundles next to the
//!   main executable (see tauri.conf.json `externalBin`).
//!
//! Responses are matched to callers by id; unsolicited `{"event": ...}` lines are
//! re-emitted to the webview as the Tauri event `engine://event`.

use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use tauri::{AppHandle, Emitter};
use tokio::sync::oneshot;

type Pending = Arc<Mutex<HashMap<u64, oneshot::Sender<Value>>>>;

pub struct Engine {
    stdin: Mutex<ChildStdin>,
    child: Mutex<Child>,
    pending: Pending,
    next_id: AtomicU64,
}

fn engine_command() -> Command {
    if let Ok(cmd) = std::env::var("LEXI_ENGINE_CMD") {
        let mut parts = cmd.split_whitespace();
        let mut c = Command::new(parts.next().unwrap_or("python3"));
        c.args(parts);
        if let Ok(cwd) = std::env::var("LEXI_ENGINE_CWD") {
            c.current_dir(cwd);
        }
        return c;
    }
    // Release: sidecar next to the executable (Tauri strips the target-triple suffix when bundling).
    if let Ok(exe) = std::env::current_exe() {
        let dir = exe.parent().map(PathBuf::from).unwrap_or_default();
        for name in ["lexi-engine", "lexi-engine.exe"] {
            let p = dir.join(name);
            if p.exists() {
                return Command::new(p);
            }
        }
    }
    // Dev fallback: run from source.
    let py = if cfg!(windows) { "python" } else { "python3" };
    let mut c = Command::new(py);
    c.args(["-m", "lexi_engine", "serve"]);
    let src = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../engine");
    c.current_dir(src);
    c
}

impl Engine {
    pub fn spawn(app: AppHandle, env: Vec<(String, String)>) -> Result<Self, String> {
        let mut cmd = engine_command();
        if cmd.get_args().next().is_none() {
            cmd.arg("serve"); // sidecar binary
        }
        cmd.env("PYTHONIOENCODING", "utf-8").env("PYTHONUNBUFFERED", "1");
        for (k, v) in env {
            cmd.env(k, v);
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
        }
        let mut child = cmd
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::inherit())
            .spawn()
            .map_err(|e| format!("failed to start lexi-engine: {e}"))?;
        let stdin = child.stdin.take().ok_or("no stdin")?;
        let stdout = child.stdout.take().ok_or("no stdout")?;
        let pending: Pending = Arc::new(Mutex::new(HashMap::new()));

        let pend = pending.clone();
        std::thread::spawn(move || {
            let reader = BufReader::new(stdout);
            for line in reader.lines() {
                let Ok(line) = line else { break };
                let Ok(msg) = serde_json::from_str::<Value>(&line) else { continue };
                if msg.get("event").is_some() {
                    let _ = app.emit("engine://event", msg);
                    continue;
                }
                if let Some(id) = msg.get("id").and_then(|v| v.as_u64()) {
                    if let Some(tx) = pend.lock().unwrap().remove(&id) {
                        let _ = tx.send(msg);
                    }
                }
            }
            // Engine exited: fail everything still waiting.
            for (_, tx) in pend.lock().unwrap().drain() {
                let _ = tx.send(json!({"error": {"message": "engine stopped"}}));
            }
            let _ = app.emit("engine://event", json!({"event": "engine.exit", "data": {}}));
        });

        Ok(Self { stdin: Mutex::new(stdin), child: Mutex::new(child), pending, next_id: AtomicU64::new(1) })
    }

    pub async fn call(&self, method: &str, params: Value) -> Result<Value, String> {
        let id = self.next_id.fetch_add(1, Ordering::SeqCst);
        let (tx, rx) = oneshot::channel();
        self.pending.lock().unwrap().insert(id, tx);
        let line = json!({"id": id, "method": method, "params": params}).to_string();
        {
            let mut w = self.stdin.lock().unwrap();
            writeln!(w, "{line}").map_err(|e| e.to_string())?;
            w.flush().map_err(|e| e.to_string())?;
        }
        let msg = rx.await.map_err(|_| "engine dropped the request".to_string())?;
        if let Some(err) = msg.get("error") {
            return Err(err.get("message").and_then(|m| m.as_str()).unwrap_or("engine error").to_string());
        }
        Ok(msg.get("result").cloned().unwrap_or(Value::Null))
    }


    pub fn kill(&self) {
        if let Ok(mut w) = self.stdin.lock() {
            let _ = writeln!(w, "{}", json!({"id": 0, "method": "shutdown"}));
        }
        if let Ok(mut c) = self.child.lock() {
            std::thread::sleep(std::time::Duration::from_millis(300));
            let _ = c.kill();
        }
    }
}
