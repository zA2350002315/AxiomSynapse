//! AxiomSynapse Native Rust Core (`synapse-core`).
//!
//! Designed as a standalone library crate so it can be launched directly via `synapse-server`
//! OR embedded in-process inside `src-tauri` for a zero-dependency single-binary desktop app.
pub mod agent;
pub mod config;
pub mod llm;
pub mod mcp;
pub mod memory;
pub mod routes;
pub mod skills;
pub mod state;
pub mod timeline;
pub mod tools;

use crate::routes::build_router;
use crate::state::AppState;
use std::net::SocketAddr;
use std::path::PathBuf;

pub async fn serve(project_root: PathBuf, host: &str, port: u16) -> anyhow::Result<()> {
    let state = AppState::new(project_root)?;
    let app = build_router(state);
    let addr: SocketAddr = format!("{host}:{port}").parse()?;
    let listener = tokio::net::TcpListener::bind(addr).await?;
    tracing::info!("✦ AxiomSynapse Rust Core → http://{addr}");
    axum::serve(listener, app).await?;
    Ok(())
}
