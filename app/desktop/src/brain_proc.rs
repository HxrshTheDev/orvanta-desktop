//! Manages the local Python agent brain process (spawn, health check, secret injection, shutdown).

use rand::distributions::Alphanumeric;
use rand::Rng;
use serde::Serialize;
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use crate::credman;

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x08000000;

#[derive(Clone, Serialize)]
pub struct BridgeInfo {
    pub url: String,
    pub ws_url: String,
    pub token: String,
    pub port: u16,
    pub ready: bool,
    pub error: Option<String>,
}

pub struct BrainSupervisor {
    inner: Mutex<BrainState>,
}

struct BrainState {
    child: Option<Child>,
    info: BridgeInfo,
}

fn free_loopback_port() -> Result<u16, String> {
    let listener = TcpListener::bind("127.0.0.1:0").map_err(|e| format!("bind port: {e}"))?;
    let port = listener
        .local_addr()
        .map_err(|e| format!("local_addr: {e}"))?
        .port();
    drop(listener);
    Ok(port)
}

fn random_token() -> String {
    rand::thread_rng()
        .sample_iter(&Alphanumeric)
        .take(40)
        .map(char::from)
        .collect()
}

fn find_python_and_root() -> Result<(PathBuf, Option<PathBuf>, PathBuf), String> {
    let exe = std::env::current_exe().unwrap_or_default();
    if let Some(dir) = exe.parent() {
        // Installed / portable bundle layout: <app_dir>/brain/python.exe
        let bundled_py = dir.join("brain").join("python.exe");
        if bundled_py.is_file() {
            let src = dir.join("brain").join("src");
            return Ok((bundled_py, src.is_dir().then_some(src), dir.to_path_buf()));
        }
        // Tauri resource layout fallback: <app_dir>/resources/brain/python.exe
        let res_py = dir.join("resources").join("brain").join("python.exe");
        if res_py.is_file() {
            let src = dir.join("resources").join("brain").join("src");
            return Ok((res_py, src.is_dir().then_some(src), dir.to_path_buf()));
        }
        // Legacy venv bundle layout fallback
        let bundled_venv = dir.join("brain").join("Scripts").join("python.exe");
        if bundled_venv.is_file() {
            let src = dir.join("brain").join("src");
            return Ok((bundled_venv, src.is_dir().then_some(src), dir.to_path_buf()));
        }
    }

    // Development mode: walk up from current exe or cwd to find workspace `agent/.venv/Scripts/python.exe`
    let mut candidates = Vec::new();
    if let Ok(cwd) = std::env::current_dir() {
        candidates.push(cwd);
    }
    if let Some(mut cur) = exe.parent().map(Path::to_path_buf) {
        for _ in 0..6 {
            candidates.push(cur.clone());
            if !cur.pop() {
                break;
            }
        }
    }
    for root in candidates {
        let py = root.join("agent").join(".venv").join("Scripts").join("python.exe");
        if py.is_file() {
            return Ok((py, Some(root.join("agent").join("src")), root));
        }
    }

    Err("Could not locate bundled Python runtime (expected brain/python.exe in application directory)".into())
}

fn brain_log_path() -> Option<PathBuf> {
    let base = std::env::var_os("APPDATA")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("LOCALAPPDATA").map(PathBuf::from))?;
    let dir = base.join("Skydive");
    std::fs::create_dir_all(&dir).ok()?;
    Some(dir.join("brain-startup.log"))
}

fn read_log_tail(path: Option<&PathBuf>) -> String {
    let Some(p) = path else {
        return String::new();
    };
    let Ok(text) = std::fs::read_to_string(p) else {
        return String::new();
    };
    text.lines()
        .rev()
        .find(|l| !l.trim().is_empty())
        .map(|l| format!(": {}", l.trim()))
        .unwrap_or_default()
}

impl BrainSupervisor {
    pub fn new() -> Self {
        let mut sup = Self {
            inner: Mutex::new(BrainState {
                child: None,
                info: BridgeInfo {
                    url: String::new(),
                    ws_url: String::new(),
                    token: String::new(),
                    port: 0,
                    ready: false,
                    error: Some("starting".into()),
                },
            }),
        };
        sup.start_or_restart();
        sup
    }

    pub fn info(&self) -> BridgeInfo {
        self.inner.lock().map(|s| s.info.clone()).unwrap_or(BridgeInfo {
            url: String::new(),
            ws_url: String::new(),
            token: String::new(),
            port: 0,
            ready: false,
            error: Some("state lock poisoned".into()),
        })
    }

    pub fn start_or_restart(&mut self) -> BridgeInfo {
        self.stop();
        let port = match free_loopback_port() {
            Ok(p) => p,
            Err(e) => {
                let info = BridgeInfo {
                    url: String::new(),
                    ws_url: String::new(),
                    token: String::new(),
                    port: 0,
                    ready: false,
                    error: Some(e),
                };
                if let Ok(mut s) = self.inner.lock() {
                    s.info = info.clone();
                }
                return info;
            }
        };
        let token = random_token();
        let (python_exe, src_path, work_dir) = match find_python_and_root() {
            Ok(v) => v,
            Err(e) => {
                let info = BridgeInfo {
                    url: String::new(),
                    ws_url: String::new(),
                    token: String::new(),
                    port,
                    ready: false,
                    error: Some(e),
                };
                if let Ok(mut s) = self.inner.lock() {
                    s.info = info.clone();
                }
                return info;
            }
        };

        let log_path = brain_log_path();
        let stderr_cfg = log_path
            .as_ref()
            .and_then(|p| std::fs::File::create(p).ok())
            .map(Stdio::from)
            .unwrap_or_else(Stdio::null);

        let mut cmd = Command::new(&python_exe);
        cmd.args([
            "-m",
            "skydive_agent.cli",
            "desktop-bridge",
            "--host",
            "127.0.0.1",
            "--port",
            &port.to_string(),
        ]);
        cmd.current_dir(&work_dir);
        cmd.env_remove("PYTHONHOME");
        if let Some(src) = src_path {
            cmd.env("PYTHONPATH", src);
        } else {
            cmd.env_remove("PYTHONPATH");
        }
        cmd.env("PYTHONNOUSERSITE", "1");
        cmd.env("PYTHONUTF8", "1");
        cmd.env("SKYDIVE_BRIDGE_TOKEN", &token);
        cmd.env("PYTHONUNBUFFERED", "1");
        for (k, v) in credman::load_env_secrets() {
            cmd.env(k, v);
        }
        cmd.stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(stderr_cfg);
        #[cfg(windows)]
        cmd.creation_flags(CREATE_NO_WINDOW);

        match cmd.spawn() {
            Ok(mut child) => {
                let url = format!("http://127.0.0.1:{port}");
                let ws_url = format!("ws://127.0.0.1:{port}/v1/desktop/ws?token={token}");
                let deadline = Instant::now() + Duration::from_secs(12);
                let mut ready = false;
                let mut err: Option<String> = None;

                while Instant::now() < deadline {
                    if let Ok(Some(status)) = child.try_wait() {
                        let tail = read_log_tail(log_path.as_ref());
                        err = Some(format!("Python brain exited early with status {status}{tail}"));
                        break;
                    }
                    if ureq::get(&format!("{url}/v1/health"))
                        .timeout(Duration::from_millis(400))
                        .call()
                        .map(|r| r.status() == 200)
                        .unwrap_or(false)
                    {
                        ready = true;
                        break;
                    }
                    std::thread::sleep(Duration::from_millis(120));
                }
                if !ready && err.is_none() {
                    err = Some("Timed out waiting for Python brain health check".into());
                }
                let info = BridgeInfo {
                    url,
                    ws_url,
                    token,
                    port,
                    ready,
                    error: err,
                };
                if let Ok(mut s) = self.inner.lock() {
                    s.child = Some(child);
                    s.info = info.clone();
                }
                info
            }
            Err(e) => {
                let info = BridgeInfo {
                    url: String::new(),
                    ws_url: String::new(),
                    token: String::new(),
                    port,
                    ready: false,
                    error: Some(format!("Failed to launch Python brain: {e}")),
                };
                if let Ok(mut s) = self.inner.lock() {
                    s.info = info.clone();
                }
                info
            }
        }
    }

    pub fn trigger_stop(&self) {
        let info = self.info();
        if !info.url.is_empty() && !info.token.is_empty() {
            let body = serde_json::json!({ "reason": "Esc pressed twice (global hook)" }).to_string();
            let _ = ureq::post(&format!("{}/v1/stop", info.url))
                .set("Authorization", &format!("Bearer {}", info.token))
                .set("Content-Type", "application/json")
                .timeout(Duration::from_millis(800))
                .send_string(&body);
        }
    }

    pub fn stop(&mut self) {
        if let Ok(mut s) = self.inner.lock() {
            if let Some(mut child) = s.child.take() {
                let _ = child.kill();
                let _ = child.wait();
            }
        }
    }
}

impl Drop for BrainSupervisor {
    fn drop(&mut self) {
        self.stop();
    }
}
