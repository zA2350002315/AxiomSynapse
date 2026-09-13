// AxiomSynapse 桌面壳：启动 Python sidecar（FastAPI :8765），端口就绪后导航到它，
// 主窗口销毁时回收 sidecar 进程。
use std::net::TcpStream;
use std::time::{Duration, Instant};
use tauri::{Manager, WindowEvent};
use tauri_plugin_shell::{process::CommandChild, ShellExt};

const PORT: u16 = 8765;

/// 轮询本地后端端口，最多等待 timeout 秒。
fn wait_for_port(timeout: u64) -> bool {
    let start = Instant::now();
    while start.elapsed() < Duration::from_secs(timeout) {
        if TcpStream::connect(("127.0.0.1", PORT)).is_ok() {
            return true;
        }
        std::thread::sleep(Duration::from_millis(400));
    }
    false
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .setup(|app| {
            // 拉起随包 Python 后端（externalBin: binaries/synapse-<triple>.exe）
            let sidecar = app
                .shell()
                .sidecar("synapse")?
                .env("SA_HOST", "127.0.0.1")
                .env("SA_PORT", PORT.to_string());
            let (mut rx, child) = sidecar.spawn()?;
            app.manage(std::sync::Mutex::new(Some(child)));

            // 排空 sidecar 事件/输出，避免管道阻塞
            tauri::async_runtime::spawn(async move {
                while rx.recv().await.is_some() {}
            });

            // 主窗口销毁时杀掉 sidecar，避免后台残留
            if let Some(win) = app.get_webview_window("main") {
                let h = app.handle().clone();
                win.on_window_event(move |event| {
                    if let WindowEvent::Destroyed = event {
                        if let Some(state) =
                            h.try_state::<std::sync::Mutex<Option<CommandChild>>>()
                        {
                            if let Ok(mut g) = state.lock() {
                                if let Some(c) = g.take() {
                                    let _ = c.kill();
                                }
                            }
                        }
                    }
                });
            }

            // 等后端就绪再导航，避免提前加载出现错误页
            let handle = app.handle().clone();
            std::thread::spawn(move || {
                if wait_for_port(90) {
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
