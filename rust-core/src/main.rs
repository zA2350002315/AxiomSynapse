use std::path::PathBuf;
use tracing_subscriber::EnvFilter;

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info")))
        .init();

    let project_root = std::env::var("SA_PROJECT_ROOT")
        .map(PathBuf::from)
        .unwrap_or_else(|_| {
            let cwd = std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."));
            if cwd.join("web").is_dir() {
                cwd
            } else if cwd.parent().map(|p| p.join("web").is_dir()).unwrap_or(false) {
                cwd.parent().unwrap().to_path_buf()
            } else {
                cwd
            }
        });

    let host = std::env::var("SA_HOST").unwrap_or_else(|_| "127.0.0.1".to_string());
    let port: u16 = std::env::var("SA_PORT")
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(8765);

    synapse_core::serve(project_root, &host, port).await
}
