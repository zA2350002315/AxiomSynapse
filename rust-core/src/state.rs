//! Shared runtime state for AxiomSynapse Rust core.
use crate::config::{load_dotenv, load_hitl_mode, resolve_workdir};
use crate::memory::MemoryStore;
use crate::timeline::TimelineStore;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Instant;
use tokio::sync::{broadcast, oneshot, RwLock};
use tokio::task::AbortHandle;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ApprovalDecision {
    pub decision: String, // "approve" | "reject"
    pub note: Option<String>,
}

#[derive(Debug)]
pub struct PendingApproval {
    pub approval_id: String,
    pub tool_call: Value,
    pub tx: oneshot::Sender<ApprovalDecision>,
}

#[derive(Clone)]
pub struct AppState {
    pub project_root: PathBuf,
    pub workdir: Arc<RwLock<PathBuf>>,
    pub hitl_mode: Arc<RwLock<String>>,
    pub max_steps: Arc<RwLock<usize>>,
    pub started_at: Instant,
    pub timeline: Arc<TimelineStore>,
    pub memory: Arc<MemoryStore>,
    pub http: reqwest::Client,
    pub ws_tx: broadcast::Sender<Value>,
    pub active_aborts: Arc<Mutex<HashMap<String, AbortHandle>>>,
    pub pending_approvals: Arc<Mutex<HashMap<String, PendingApproval>>>,
}

impl AppState {
    pub fn new(project_root: PathBuf) -> anyhow::Result<Self> {
        let _ = load_dotenv(&project_root);
        let workdir = resolve_workdir(&project_root);
        let hitl_mode = load_hitl_mode(&project_root);
        let data_dir = project_root.join("data");
        std::fs::create_dir_all(&data_dir)?;
        let timeline = TimelineStore::open(&data_dir.join("rust_timeline.db"), &data_dir.join("timeline_blobs"))?;
        let memory = MemoryStore::open(&data_dir.join("rust_memory.db"))?;
        let (ws_tx, _) = broadcast::channel(256);
        let http = reqwest::Client::builder()
            .timeout(std::time::Duration::from_secs(180))
            .build()?;

        Ok(Self {
            project_root,
            workdir: Arc::new(RwLock::new(workdir)),
            hitl_mode: Arc::new(RwLock::new(hitl_mode)),
            max_steps: Arc::new(RwLock::new(24)),
            started_at: Instant::now(),
            timeline: Arc::new(timeline),
            memory: Arc::new(memory),
            http,
            ws_tx,
            active_aborts: Arc::new(Mutex::new(HashMap::new())),
            pending_approvals: Arc::new(Mutex::new(HashMap::new())),
        })
    }

    pub async fn current_workdir(&self) -> PathBuf {
        self.workdir.read().await.clone()
    }

    pub async fn current_hitl_mode(&self) -> String {
        self.hitl_mode.read().await.clone()
    }
}
