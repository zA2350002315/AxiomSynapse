//! Native Rust SQLite Long-Term Memory Store (atomic facts, preferences, lessons, brief).
use anyhow::{anyhow, Result};
use chrono::Utc;
use rusqlite::{params, Connection};
use serde::{Deserialize, Serialize};
use std::path::Path;
use std::sync::Mutex;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MemoryEntry {
    pub id: i64,
    pub kind: String,
    pub content: String,
    pub source: String,
    pub status: String,
    pub importance: i64,
    pub hit_count: i64,
    pub created_at: i64,
}

pub struct MemoryStore {
    conn: Mutex<Connection>,
}

impl MemoryStore {
    pub fn open(db_path: &Path) -> Result<Self> {
        let conn = Connection::open(db_path)?;
        conn.execute_batch(
            "PRAGMA journal_mode=WAL;
             CREATE TABLE IF NOT EXISTS memories (
                 id INTEGER PRIMARY KEY AUTOINCREMENT,
                 kind TEXT NOT NULL DEFAULT 'fact',
                 content TEXT NOT NULL,
                 source TEXT NOT NULL DEFAULT 'user',
                 status TEXT NOT NULL DEFAULT 'active',
                 importance INTEGER NOT NULL DEFAULT 3,
                 hit_count INTEGER NOT NULL DEFAULT 0,
                 created_at INTEGER NOT NULL
             );
             CREATE TABLE IF NOT EXISTS memory_brief (
                 id INTEGER PRIMARY KEY CHECK (id = 1),
                 content TEXT NOT NULL DEFAULT '',
                 updated_at INTEGER NOT NULL
             );",
        )?;
        Ok(Self { conn: Mutex::new(conn) })
    }

    pub fn add(&self, kind: &str, content: &str, source: &str, importance: i64) -> Result<MemoryEntry> {
        let now = Utc::now().timestamp();
        let conn = self.conn.lock().map_err(|_| anyhow!("memory db lock"))?;
        conn.execute(
            "INSERT INTO memories(kind, content, source, status, importance, hit_count, created_at)
             VALUES (?1, ?2, ?3, 'active', ?4, 0, ?5)",
            params![kind, content.trim(), source, importance.clamp(1, 5), now],
        )?;
        let id = conn.last_insert_rowid();
        Ok(MemoryEntry {
            id,
            kind: kind.to_string(),
            content: content.trim().to_string(),
            source: source.to_string(),
            status: "active".to_string(),
            importance: importance.clamp(1, 5),
            hit_count: 0,
            created_at: now,
        })
    }

    pub fn list(&self, query: &str, kind: Option<&str>, limit: usize) -> Result<Vec<MemoryEntry>> {
        let conn = self.conn.lock().map_err(|_| anyhow!("memory db lock"))?;
        let q = query.trim().to_lowercase();
        let mut stmt = conn.prepare(
            "SELECT id, kind, content, source, status, importance, hit_count, created_at
             FROM memories ORDER BY importance DESC, created_at DESC LIMIT 300",
        )?;
        let rows = stmt.query_map([], |r| {
            Ok(MemoryEntry {
                id: r.get(0)?,
                kind: r.get(1)?,
                content: r.get(2)?,
                source: r.get(3)?,
                status: r.get(4)?,
                importance: r.get(5)?,
                hit_count: r.get(6)?,
                created_at: r.get(7)?,
            })
        })?;
        let mut out = Vec::new();
        for item in rows.flatten() {
            if let Some(k) = kind.filter(|s| !s.is_empty() && *s != "all") {
                if item.kind != k {
                    continue;
                }
            }
            if !q.is_empty() && !item.content.to_lowercase().contains(&q) {
                continue;
            }
            out.push(item);
            if out.len() >= limit {
                break;
            }
        }
        Ok(out)
    }

    pub fn search_active(&self, query: &str, limit: usize) -> Vec<MemoryEntry> {
        let all = self.list("", None, 200).unwrap_or_default();
        let active: Vec<MemoryEntry> = all.into_iter().filter(|m| m.status == "active").collect();
        let q_tokens: Vec<String> = query
            .to_lowercase()
            .split(|c: char| !c.is_alphanumeric() && !('\u{4e00}'..='\u{9fff}').contains(&c))
            .filter(|s| s.len() >= 2)
            .map(|s| s.to_string())
            .collect();

        let mut scored: Vec<(i64, MemoryEntry)> = active
            .into_iter()
            .map(|m| {
                let low = m.content.to_lowercase();
                let mut score = m.importance * 2;
                for tok in &q_tokens {
                    if low.contains(tok) {
                        score += 5;
                    }
                }
                if m.kind == "preference" {
                    score += 3;
                }
                (score, m)
            })
            .collect();
        scored.sort_by(|a, b| b.0.cmp(&a.0));
        scored.into_iter().take(limit).map(|(_, m)| m).collect()
    }

    pub fn set_status(&self, id: i64, status: &str) -> Result<()> {
        let conn = self.conn.lock().map_err(|_| anyhow!("memory db lock"))?;
        conn.execute("UPDATE memories SET status = ?1 WHERE id = ?2", params![status, id])?;
        Ok(())
    }

    pub fn delete(&self, id: i64) -> Result<()> {
        let conn = self.conn.lock().map_err(|_| anyhow!("memory db lock"))?;
        conn.execute("DELETE FROM memories WHERE id = ?1", params![id])?;
        Ok(())
    }

    pub fn get_brief(&self) -> (String, Option<i64>) {
        let Ok(conn) = self.conn.lock() else {
            return (String::new(), None);
        };
        conn.query_row("SELECT content, updated_at FROM memory_brief WHERE id = 1", [], |r| {
            Ok((r.get::<_, String>(0)?, Some(r.get::<_, i64>(1)?)))
        })
        .unwrap_or((String::new(), None))
    }

    pub fn set_brief(&self, content: &str) -> Result<i64> {
        let now = Utc::now().timestamp();
        let conn = self.conn.lock().map_err(|_| anyhow!("memory db lock"))?;
        conn.execute(
            "INSERT INTO memory_brief(id, content, updated_at) VALUES (1, ?1, ?2)
             ON CONFLICT(id) DO UPDATE SET content=excluded.content, updated_at=excluded.updated_at",
            params![content, now],
        )?;
        Ok(now)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn test_memory_crud_search_and_brief() {
        let dir = tempdir().unwrap();
        let store = MemoryStore::open(&dir.path().join("mem.db")).unwrap();

        let e1 = store.add("preference", "用户偏好纯 Rust 技术栈与极简 Codex 风格 UI", "user", 5).unwrap();
        let e2 = store.add("fact", "本地服务运行在 127.0.0.1:8765", "agent", 3).unwrap();

        let all = store.list("", None, 20).unwrap();
        assert_eq!(all.len(), 2);

        let hits = store.search_active("Rust UI", 5);
        assert_eq!(hits[0].id, e1.id);

        store.set_status(e2.id, "retracted").unwrap();
        let active_only = store.search_active("8765", 5);
        assert!(active_only.iter().all(|m| m.id != e2.id));

        store.set_brief("AxiomSynapse 核心档案").unwrap();
        let (brief, ts) = store.get_brief();
        assert_eq!(brief, "AxiomSynapse 核心档案");
        assert!(ts.is_some());

        store.delete(e1.id).unwrap();
        assert_eq!(store.list("", None, 20).unwrap().len(), 1);
    }
}
