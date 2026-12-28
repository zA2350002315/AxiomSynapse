//! Native Rust SKILL.md Skills Library manager (`.skills/<name>/SKILL.md`).
use anyhow::{anyhow, Result};
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SkillMeta {
    pub name: String,
    pub description: String,
    pub path: String,
    pub trust: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SkillDetail {
    pub name: String,
    pub description: String,
    pub body: String,
    pub path: String,
}

fn skills_root(project_root: &Path) -> PathBuf {
    let dir = project_root.join(".skills");
    let _ = fs::create_dir_all(&dir);
    dir
}

fn extract_description(body: &str) -> String {
    let mut in_fm = false;
    for (idx, line) in body.lines().enumerate() {
        let t = line.trim();
        if idx == 0 && t == "---" {
            in_fm = true;
            continue;
        }
        if in_fm {
            if t == "---" {
                in_fm = false;
                continue;
            }
            if let Some(rest) = t.strip_prefix("description:") {
                return rest.trim().trim_matches('"').trim_matches('\'').to_string();
            }
        } else if !t.is_empty() && !t.starts_with('#') {
            return t.chars().take(120).collect();
        }
    }
    String::new()
}

pub fn list_skills(project_root: &Path) -> Vec<SkillMeta> {
    let root = skills_root(project_root);
    let mut out = Vec::new();
    if let Ok(entries) = fs::read_dir(&root) {
        for e in entries.flatten() {
            let p = e.path();
            if !p.is_dir() {
                continue;
            }
            let skill_md = p.join("SKILL.md");
            if !skill_md.is_file() {
                continue;
            }
            let name = e.file_name().to_string_lossy().to_string();
            let body = fs::read_to_string(&skill_md).unwrap_or_default();
            out.push(SkillMeta {
                name,
                description: extract_description(&body),
                path: skill_md.to_string_lossy().to_string(),
                trust: "local".to_string(),
            });
        }
    }
    out.sort_by(|a, b| a.name.cmp(&b.name));
    out
}

pub fn get_skill(project_root: &Path, name: &str) -> Result<SkillDetail> {
    let safe = sanitize_name(name)?;
    let skill_md = skills_root(project_root).join(&safe).join("SKILL.md");
    let body = fs::read_to_string(&skill_md).map_err(|_| anyhow!("技能不存在: {safe}"))?;
    Ok(SkillDetail {
        name: safe,
        description: extract_description(&body),
        body,
        path: skill_md.to_string_lossy().to_string(),
    })
}

pub fn save_skill(project_root: &Path, name: &str, body: &str) -> Result<SkillMeta> {
    let safe = sanitize_name(name)?;
    let dir = skills_root(project_root).join(&safe);
    fs::create_dir_all(&dir)?;
    let skill_md = dir.join("SKILL.md");
    fs::write(&skill_md, body)?;
    Ok(SkillMeta {
        name: safe,
        description: extract_description(body),
        path: skill_md.to_string_lossy().to_string(),
        trust: "local".to_string(),
    })
}

pub fn delete_skill(project_root: &Path, name: &str) -> Result<()> {
    let safe = sanitize_name(name)?;
    let dir = skills_root(project_root).join(&safe);
    if dir.is_dir() {
        fs::remove_dir_all(&dir)?;
    }
    Ok(())
}

fn sanitize_name(raw: &str) -> Result<String> {
    let s: String = raw
        .trim()
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_')
        .collect();
    if s.is_empty() {
        return Err(anyhow!("无效技能名"));
    }
    Ok(s)
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn test_skills_lifecycle() {
        let dir = tempdir().unwrap();
        let root = dir.path();
        let body = "---\ndescription: 自动化代码审查技能\n---\n# Review\n检查空指针与边界条件。";

        let meta = save_skill(root, "code-review", body).unwrap();
        assert_eq!(meta.name, "code-review");
        assert_eq!(meta.description, "自动化代码审查技能");

        let list = list_skills(root);
        assert_eq!(list.len(), 1);

        let detail = get_skill(root, "code-review").unwrap();
        assert!(detail.body.contains("边界条件"));

        delete_skill(root, "code-review").unwrap();
        assert!(list_skills(root).is_empty());
    }
}
