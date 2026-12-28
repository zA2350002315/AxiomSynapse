//! Dual-Timeline Engine: Content-Addressed Workspace Snapshots + Conversation Checkpoints + Fork & A/B Lab.
//!
//! Every checkpoint atomically links:
//!   1. Exact conversation `messages` JSON at that turn
//!   2. Content-addressed SHA-256 manifest of all text/small files in the workspace
//!
//! This enables:
//!   - Instant Time-Travel Restore (conversation + local files roll back together)
//!   - Isolated Dual-Branch Forking (materialize a checkpoint into 2 sandbox dirs, run Branch A & B concurrently)
//!   - Exact File-Level Unified Diffs & One-Click Adopt Winner into the live workspace
use anyhow::{anyhow, Context, Result};
use chrono::Utc;
use rusqlite::{params, Connection};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};
use similar::TextDiff;
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use uuid::Uuid;
use walkdir::WalkDir;

const SKIP_DIRS: &[&str] = &[
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "target",
    "dist",
    "build",
    ".cache",
    ".synapse_forks",
    "data",
];
const MAX_SNAPSHOT_FILE_BYTES: u64 = 512 * 1024; // 512 KB per file for instant snapshots
const MAX_SNAPSHOT_FILES: usize = 600;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TimelineCheckpoint {
    pub id: String,
    pub thread_id: String,
    pub parent_id: Option<String>,
    pub label: String,
    pub message_count: usize,
    pub file_count: usize,
    pub workdir: String,
    pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FileDiffEntry {
    pub path: String,
    pub status: String, // "added" | "modified" | "deleted"
    pub additions: usize,
    pub deletions: usize,
    pub diff: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ForkBranchResult {
    pub branch_id: String,
    pub label: String,
    pub model: String,
    pub prompt: String,
    pub status: String, // "running" | "done" | "error"
    pub reply: String,
    pub error: Option<String>,
    pub duration_ms: u64,
    pub total_tokens: u64,
    pub sandbox_dir: String,
    pub diffs: Vec<FileDiffEntry>,
    pub total_additions: usize,
    pub total_deletions: usize,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ForkExperiment {
    pub id: String,
    pub thread_id: String,
    pub checkpoint_id: String,
    pub created_at: String,
    pub adopted_branch: Option<String>,
    pub branches: Vec<ForkBranchResult>,
}

pub struct TimelineStore {
    conn: Mutex<Connection>,
    blobs_dir: PathBuf,
}

impl TimelineStore {
    pub fn open(db_path: &Path, blobs_dir: &Path) -> Result<Self> {
        fs::create_dir_all(blobs_dir)?;
        let conn = Connection::open(db_path)?;
        conn.execute_batch(
            "PRAGMA journal_mode=WAL;
             CREATE TABLE IF NOT EXISTS sessions (
                 id TEXT PRIMARY KEY,
                 title TEXT NOT NULL,
                 messages_json TEXT NOT NULL,
                 updated_at INTEGER NOT NULL
             );
             CREATE TABLE IF NOT EXISTS timeline_checkpoints (
                 id TEXT PRIMARY KEY,
                 thread_id TEXT NOT NULL,
                 parent_id TEXT,
                 label TEXT NOT NULL,
                 messages_json TEXT NOT NULL,
                 manifest_json TEXT NOT NULL,
                 workdir TEXT NOT NULL,
                 created_at TEXT NOT NULL
             );
             CREATE INDEX IF NOT EXISTS idx_cp_thread ON timeline_checkpoints(thread_id, created_at);
             CREATE TABLE IF NOT EXISTS fork_experiments (
                 id TEXT PRIMARY KEY,
                 thread_id TEXT NOT NULL,
                 checkpoint_id TEXT NOT NULL,
                 payload_json TEXT NOT NULL,
                 created_at TEXT NOT NULL
             );",
        )?;
        Ok(Self {
            conn: Mutex::new(conn),
            blobs_dir: blobs_dir.to_path_buf(),
        })
    }

    // ---------------- Sessions ----------------

    pub fn save_session(&self, id: &str, title: &str, messages: &Value) -> Result<()> {
        let now = Utc::now().timestamp_millis();
        let msg_json = serde_json::to_string(messages)?;
        let conn = self.conn.lock().map_err(|_| anyhow!("db lock poisoned"))?;
        conn.execute(
            "INSERT INTO sessions(id, title, messages_json, updated_at)
             VALUES (?1, ?2, ?3, ?4)
             ON CONFLICT(id) DO UPDATE SET title=excluded.title, messages_json=excluded.messages_json, updated_at=excluded.updated_at",
            params![id, title, msg_json, now],
        )?;
        Ok(())
    }

    pub fn list_sessions(&self) -> Result<Value> {
        let conn = self.conn.lock().map_err(|_| anyhow!("db lock poisoned"))?;
        let mut stmt = conn.prepare(
            "SELECT id, title, messages_json, updated_at FROM sessions ORDER BY updated_at DESC LIMIT 200",
        )?;
        let mut sessions = serde_json::Map::new();
        let rows = stmt.query_map([], |row| {
            let id: String = row.get(0)?;
            let title: String = row.get(1)?;
            let messages_raw: String = row.get(2)?;
            let ts: i64 = row.get(3)?;
            Ok((id, title, messages_raw, ts))
        })?;
        for r in rows.flatten() {
            let msgs: Value = serde_json::from_str(&r.2).unwrap_or_else(|_| Value::Array(vec![]));
            sessions.insert(
                r.0,
                serde_json::json!({
                    "title": r.1,
                    "messages": msgs,
                    "ts": r.3,
                }),
            );
        }
        Ok(Value::Object(sessions))
    }

    pub fn load_session_messages(&self, id: &str) -> Result<Vec<Value>> {
        let conn = self.conn.lock().map_err(|_| anyhow!("db lock poisoned"))?;
        let mut stmt = conn.prepare("SELECT messages_json FROM sessions WHERE id = ?1")?;
        let res = stmt.query_row(params![id], |row| row.get::<_, String>(0));
        match res {
            Ok(raw) => Ok(serde_json::from_str(&raw).unwrap_or_default()),
            Err(rusqlite::Error::QueryReturnedNoRows) => Ok(vec![]),
            Err(e) => Err(e.into()),
        }
    }

    pub fn delete_session(&self, id: &str) -> Result<()> {
        let conn = self.conn.lock().map_err(|_| anyhow!("db lock poisoned"))?;
        conn.execute("DELETE FROM sessions WHERE id = ?1", params![id])?;
        Ok(())
    }

    // ---------------- Content-Addressed Workspace Snapshots ----------------

    fn put_blob(&self, bytes: &[u8]) -> Result<String> {
        let mut hasher = Sha256::new();
        hasher.update(bytes);
        let hash = hex::encode(hasher.finalize());
        let blob_path = self.blobs_dir.join(&hash);
        if !blob_path.exists() {
            fs::write(&blob_path, bytes)?;
        }
        Ok(hash)
    }

    fn get_blob(&self, hash: &str) -> Result<Vec<u8>> {
        let blob_path = self.blobs_dir.join(hash);
        fs::read(&blob_path).with_context(|| format!("missing blob {hash}"))
    }

    pub fn snapshot_dir(&self, root: &Path) -> Result<BTreeMap<String, String>> {
        let mut manifest = BTreeMap::new();
        if !root.is_dir() {
            return Ok(manifest);
        }
        for entry in WalkDir::new(root)
            .into_iter()
            .filter_entry(|e| {
                if e.depth() == 0 {
                    return true;
                }
                let name = e.file_name().to_string_lossy();
                if e.file_type().is_dir() && SKIP_DIRS.iter().any(|s| *s == name.as_ref()) {
                    return false;
                }
                true
            })
            .flatten()
        {
            if !entry.file_type().is_file() {
                continue;
            }
            if manifest.len() >= MAX_SNAPSHOT_FILES {
                break;
            }
            let Ok(meta) = entry.metadata() else { continue };
            if meta.len() > MAX_SNAPSHOT_FILE_BYTES {
                continue;
            }
            let Ok(rel) = entry.path().strip_prefix(root) else { continue };
            let rel_str = rel.to_string_lossy().replace('\\', "/");
            if let Ok(bytes) = fs::read(entry.path()) {
                if let Ok(hash) = self.put_blob(&bytes) {
                    manifest.insert(rel_str, hash);
                }
            }
        }
        Ok(manifest)
    }

    /// Create a dual checkpoint linking current conversation messages + current workspace files.
    pub fn create_checkpoint(
        &self,
        thread_id: &str,
        parent_id: Option<&str>,
        label: &str,
        messages: &[Value],
        workdir: &Path,
    ) -> Result<TimelineCheckpoint> {
        let id = format!("cp-{}", &Uuid::new_v4().simple().to_string()[..10]);
        let manifest = self.snapshot_dir(workdir)?;
        let created_at = Utc::now().to_rfc3339();
        let messages_json = serde_json::to_string(messages)?;
        let manifest_json = serde_json::to_string(&manifest)?;
        let wd_str = workdir.to_string_lossy().to_string();

        let conn = self.conn.lock().map_err(|_| anyhow!("db lock poisoned"))?;
        conn.execute(
            "INSERT INTO timeline_checkpoints(id, thread_id, parent_id, label, messages_json, manifest_json, workdir, created_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)",
            params![id, thread_id, parent_id, label, messages_json, manifest_json, wd_str, created_at],
        )?;

        Ok(TimelineCheckpoint {
            id,
            thread_id: thread_id.to_string(),
            parent_id: parent_id.map(|s| s.to_string()),
            label: label.to_string(),
            message_count: messages.len(),
            file_count: manifest.len(),
            workdir: wd_str,
            created_at,
        })
    }

    pub fn list_checkpoints(&self, thread_id: &str) -> Result<Vec<TimelineCheckpoint>> {
        let conn = self.conn.lock().map_err(|_| anyhow!("db lock poisoned"))?;
        let mut stmt = conn.prepare(
            "SELECT id, thread_id, parent_id, label, messages_json, manifest_json, workdir, created_at
             FROM timeline_checkpoints WHERE thread_id = ?1 ORDER BY created_at DESC LIMIT 50",
        )?;
        let rows = stmt.query_map(params![thread_id], |row| {
            let msgs_raw: String = row.get(4)?;
            let man_raw: String = row.get(5)?;
            let msgs: Vec<Value> = serde_json::from_str(&msgs_raw).unwrap_or_default();
            let man: BTreeMap<String, String> = serde_json::from_str(&man_raw).unwrap_or_default();
            Ok(TimelineCheckpoint {
                id: row.get(0)?,
                thread_id: row.get(1)?,
                parent_id: row.get(2)?,
                label: row.get(3)?,
                message_count: msgs.len(),
                file_count: man.len(),
                workdir: row.get(6)?,
                created_at: row.get(7)?,
            })
        })?;
        Ok(rows.flatten().collect())
    }

    pub fn load_checkpoint_data(
        &self,
        checkpoint_id: &str,
    ) -> Result<(TimelineCheckpoint, Vec<Value>, BTreeMap<String, String>)> {
        let conn = self.conn.lock().map_err(|_| anyhow!("db lock poisoned"))?;
        let mut stmt = conn.prepare(
            "SELECT id, thread_id, parent_id, label, messages_json, manifest_json, workdir, created_at
             FROM timeline_checkpoints WHERE id = ?1",
        )?;
        stmt.query_row(params![checkpoint_id], |row| {
            let msgs_raw: String = row.get(4)?;
            let man_raw: String = row.get(5)?;
            let msgs: Vec<Value> = serde_json::from_str(&msgs_raw).unwrap_or_default();
            let man: BTreeMap<String, String> = serde_json::from_str(&man_raw).unwrap_or_default();
            let cp = TimelineCheckpoint {
                id: row.get(0)?,
                thread_id: row.get(1)?,
                parent_id: row.get(2)?,
                label: row.get(3)?,
                message_count: msgs.len(),
                file_count: man.len(),
                workdir: row.get(6)?,
                created_at: row.get(7)?,
            };
            Ok((cp, msgs, man))
        })
        .with_context(|| format!("checkpoint not found: {checkpoint_id}"))
    }

    /// Materialize a checkpoint's file manifest into a target directory (used for both Time-Travel Restore & Fork Sandboxes).
    pub fn materialize_manifest(&self, manifest: &BTreeMap<String, String>, target_dir: &Path, clean_extra: bool) -> Result<usize> {
        fs::create_dir_all(target_dir)?;
        if clean_extra {
            let current = self.snapshot_dir(target_dir)?;
            for rel in current.keys() {
                if !manifest.contains_key(rel) {
                    let p = target_dir.join(rel);
                    let _ = fs::remove_file(p);
                }
            }
        }
        let mut written = 0usize;
        for (rel, hash) in manifest {
            let dest = target_dir.join(rel);
            if let Some(parent) = dest.parent() {
                fs::create_dir_all(parent)?;
            }
            let bytes = self.get_blob(hash)?;
            fs::write(&dest, bytes)?;
            written += 1;
        }
        Ok(written)
    }

    /// Compute unified file diffs between a base manifest and a modified sandbox directory.
    pub fn diff_against_manifest(
        &self,
        base: &BTreeMap<String, String>,
        sandbox_dir: &Path,
    ) -> Result<(Vec<FileDiffEntry>, usize, usize)> {
        let after = self.snapshot_dir(sandbox_dir)?;
        let all_keys: BTreeSet<&String> = base.keys().chain(after.keys()).collect();
        let mut diffs = Vec::new();
        let mut total_add = 0usize;
        let mut total_del = 0usize;

        for rel in all_keys {
            let before_hash = base.get(rel);
            let after_hash = after.get(rel);
            if before_hash == after_hash {
                continue;
            }
            let old_text = before_hash
                .and_then(|h| self.get_blob(h).ok())
                .map(|b| String::from_utf8_lossy(&b).into_owned())
                .unwrap_or_default();
            let new_text = after_hash
                .and_then(|h| self.get_blob(h).ok())
                .map(|b| String::from_utf8_lossy(&b).into_owned())
                .unwrap_or_default();

            let status = match (before_hash, after_hash) {
                (None, Some(_)) => "added",
                (Some(_), None) => "deleted",
                _ => "modified",
            };

            let diff = TextDiff::from_lines(&old_text, &new_text);
            let mut adds = 0usize;
            let mut dels = 0usize;
            let mut rendered = String::new();
            for change in diff.iter_all_changes() {
                match change.tag() {
                    similar::ChangeTag::Insert => {
                        adds += 1;
                        rendered.push('+');
                        rendered.push_str(change.value());
                    }
                    similar::ChangeTag::Delete => {
                        dels += 1;
                        rendered.push('-');
                        rendered.push_str(change.value());
                    }
                    similar::ChangeTag::Equal => {}
                }
                if rendered.len() > 8000 {
                    rendered.push_str("\n... (diff truncated)");
                    break;
                }
            }
            total_add += adds;
            total_del += dels;
            diffs.push(FileDiffEntry {
                path: rel.clone(),
                status: status.to_string(),
                additions: adds,
                deletions: dels,
                diff: rendered,
            });
        }
        Ok((diffs, total_add, total_del))
    }

    pub fn save_experiment(&self, exp: &ForkExperiment) -> Result<()> {
        let payload = serde_json::to_string(exp)?;
        let conn = self.conn.lock().map_err(|_| anyhow!("db lock poisoned"))?;
        conn.execute(
            "INSERT INTO fork_experiments(id, thread_id, checkpoint_id, payload_json, created_at)
             VALUES (?1, ?2, ?3, ?4, ?5)
             ON CONFLICT(id) DO UPDATE SET payload_json=excluded.payload_json",
            params![exp.id, exp.thread_id, exp.checkpoint_id, payload, exp.created_at],
        )?;
        Ok(())
    }

    pub fn get_experiment(&self, exp_id: &str) -> Result<ForkExperiment> {
        let conn = self.conn.lock().map_err(|_| anyhow!("db lock poisoned"))?;
        let raw: String = conn.query_row(
            "SELECT payload_json FROM fork_experiments WHERE id = ?1",
            params![exp_id],
            |r| r.get(0),
        )?;
        Ok(serde_json::from_str(&raw)?)
    }

    pub fn list_experiments(&self, thread_id: Option<&str>) -> Result<Vec<ForkExperiment>> {
        let conn = self.conn.lock().map_err(|_| anyhow!("db lock poisoned"))?;
        let mut out = Vec::new();
        if let Some(tid) = thread_id.filter(|s| !s.is_empty()) {
            let mut stmt = conn.prepare(
                "SELECT payload_json FROM fork_experiments WHERE thread_id = ?1 ORDER BY created_at DESC LIMIT 20",
            )?;
            let rows = stmt.query_map(params![tid], |r| r.get::<_, String>(0))?;
            for raw in rows.flatten() {
                if let Ok(exp) = serde_json::from_str::<ForkExperiment>(&raw) {
                    out.push(exp);
                }
            }
        } else {
            let mut stmt = conn.prepare(
                "SELECT payload_json FROM fork_experiments ORDER BY created_at DESC LIMIT 20",
            )?;
            let rows = stmt.query_map([], |r| r.get::<_, String>(0))?;
            for raw in rows.flatten() {
                if let Ok(exp) = serde_json::from_str::<ForkExperiment>(&raw) {
                    out.push(exp);
                }
            }
        }
        Ok(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn test_dual_timeline_snapshot_restore_and_diff() {
        let dir = tempdir().unwrap();
        let ws = dir.path().join("ws");
        fs::create_dir_all(&ws).unwrap();
        fs::write(ws.join("hello.txt"), "line1\nline2\n").unwrap();

        let store = TimelineStore::open(&dir.path().join("t.db"), &dir.path().join("blobs")).unwrap();
        let msgs = vec![serde_json::json!({"role": "user", "content": "hi"})];
        let cp = store.create_checkpoint("t1", None, "initial", &msgs, &ws).unwrap();
        assert_eq!(cp.file_count, 1);

        // Mutate workspace and verify diff + restore
        fs::write(ws.join("hello.txt"), "line1\nline2_changed\nline3\n").unwrap();
        fs::write(ws.join("extra.txt"), "new file\n").unwrap();

        let (_, _, manifest) = store.load_checkpoint_data(&cp.id).unwrap();
        let (diffs, adds, dels) = store.diff_against_manifest(&manifest, &ws).unwrap();
        assert_eq!(diffs.len(), 2);
        assert!(adds >= 3);
        assert_eq!(dels, 1);

        // Time-travel restore reverts both modified and extra files
        store.materialize_manifest(&manifest, &ws, true).unwrap();
        assert_eq!(fs::read_to_string(ws.join("hello.txt")).unwrap(), "line1\nline2\n");
        assert!(!ws.join("extra.txt").exists());
    }
}
