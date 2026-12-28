// AxiomSynapse 原生桌面壳：进程内直接嵌入 Rust 核心引擎（synapse-core），
// 零 Python 依赖、毫秒级启动、窗口关闭自动退出。
use std::net::TcpStream;
use std::path::PathBuf;
use std::time::{Duration, Instant};
use tauri::Manager;

const PORT: u16 = 8765;

fn wait_for_port(timeout_ms: u64) -> bool {
    let start = Instant::now();
    while start.elapsed() < Duration::from_millis(timeout_ms) {
        if TcpStream::connect(("127.0.0.1", PORT)).is_ok() {
            return true;
        }
        std::thread::sleep(Duration::from_millis(80));
    }
    false
}

fn resolve_project_root(app: &tauri::App) -> PathBuf {
    if let Ok(env_root) = std::env::var("SA_PROJECT_ROOT") {
        let p = PathBuf::from(env_root);
        if p.exists() {
            return p;
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        if cwd.join("web").is_dir() {
            return cwd;
        }
        if let Some(parent) = cwd.parent() {
            if parent.join("web").is_dir() {
                return parent.to_path_buf();
            }
        }
    }
    app.path()
        .resource_dir()
        .unwrap_or_else(|_| std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")))
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .setup(|app| {
            let root = resolve_project_root(app);
            // 进程内直接启动原生 Rust Axum + Tokio 核心引擎（零 Python sidecar）
            tauri::async_runtime::spawn(async move {
                if let Err(err) = synapse_core::serve(root, "127.0.0.1", PORT).await {
                    eprintln!("[synapse-core] server exited: {err}");
                }
            });

            let handle = app.handle().clone();
            std::thread::spawn(move || {
                if wait_for_port(15_000) {
                    if let Some(win) = handle.get_webview_window("main") {
                        if let Ok(u) = tauri::Url::parse(&format!("http://127.0.0.1:{PORT}/")) {
                            let _ = win.navigate(u);
                        }
                    }
                }
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![])
        .run(tauri::generate_context!())
        .expect("error while running AxiomSynapse");
}
