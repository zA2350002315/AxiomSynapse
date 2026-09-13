// AxiomSynapse 桌面壳：启动 Python sidecar（FastAPI :8765），端口就绪后导航到它，
// 应用退出时回收 sidecar 进程。
use futures_util::StreamExt;
use std::net::TcpStream;
use std::time::{Duration, Instant};
use tauri::{Manager, RunEvent};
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
            app.manage(child);

            // 排空 sidecar 事件/输出，避免管道阻塞
            tauri::async_runtime::spawn(async move {
                while let Some(_ev) = rx.next().await {}
            });

            // 等后端就绪再导航，避免提前加载出现错误页
            let handle = app.handle().clone();
            std::thread::spawn(move || {
                if wait_for_port(90) {
                    if let Some(win) = handle.get_webview_window("main") {
                        if let Ok(u) =
                            tauri::Url::parse(&format!("http://127.0.0.1:{PORT}/"))
                        {
                            let _ = win.navigate(u);
                        }
                    }
                }
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![])
        .run(tauri::generate_context!(), |app_handle, event| {
            if let RunEvent::ExitRequested { .. } = event {
                if let Some(state) = app_handle.try_state::<CommandChild>() {
                    let _ = state.kill();
                }
            }
        });
}
