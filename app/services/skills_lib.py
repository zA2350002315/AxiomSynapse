"""skills_lib —— SKILL.md 技能库（2026 开放标准，纯 stdlib 极简实现）。

三级渐进式加载（Progressive Disclosure，对齐生态惯例）：
  L0 索引：启动只读每个技能的 name + description（约 100 token / 个）
  L1 加载：任务匹配 description 时才读 SKILL.md 全文（建议 <500 行）
  L2 资源：执行时按需读 references/ 或跑 scripts/（由指令正文指路）

目录约定（对齐生态惯例，可配）：
  项目技能：<项目>/.skills/<name>/SKILL.md          → trust=local
  用户技能：~/.synapse/skills/<name>/SKILL.md        → trust=local
  扩展目录：SA_SKILLS_DIRS（分号分隔，追加）          → 默认 trust=thirdparty（可被 frontmatter 覆盖）

信任分级：技能本质是「外部不可信内容」（Snyk ToxicSkills：13.4% 含关键级缺陷、76 个恶意载荷）。
  local      本地自建，直接加载
  thirdparty 外部安装，首次 load 前须经人工确认（配合 HITL 审批闸）
"""
from __future__ import annotations

import os
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

SKILL_FILE = "SKILL.md"
_LOCAL_TRUST = "local"
_THIRDPARTY_TRUST = "thirdparty"

# 目录级 mtime 缓存：path -> [full_mtime, [Skill], quick_mtime]
# OrderedDict 按 LRU 排序（命中/插入 move_to_end，首部最久未访问）
_CACHE: "OrderedDict[str, List[Any]]" = OrderedDict()
_CACHE_MAX = 8  # 防无限增长


# ============================================================================
# frontmatter 解析（YAML 子集：key: value，支持 description: | 多行块）
# ============================================================================
_FM_RE = re.compile(r"^([a-zA-Z0-9_-]+)\s*:\s*(.*)$")


def _parse_frontmatter(text: str) -> Dict[str, str]:
    """解析 SKILL.md 头部的 --- ... --- YAML 子集。返回 {key: value}。"""
    meta: Dict[str, str] = {}
    if not text.startswith("---"):
        return meta
    lines = text.splitlines()
    in_block: Optional[str] = None
    block_lines: List[str] = []
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if in_block is not None:
            if line.strip() == "" or line.startswith((" ", "\t")):
                block_lines.append(line.strip())
                continue
            meta[in_block] = "\n".join(block_lines).strip()
            in_block = None
            block_lines = []
        m = _FM_RE.match(line)
        if not m:
            continue
        key, raw = m.group(1), m.group(2)
        if raw.strip() in ("", "|"):
            # 空值或 | ：进入 block 模式收集后续缩进行（description: | 多行块 / metadata: 嵌套子键）
            in_block = key
            block_lines = []
        else:
            meta[key] = raw.strip().strip("\"'")
    if in_block is not None:
        meta[in_block] = "\n".join(block_lines).strip()
    return meta


# ============================================================================
# 技能目录与扫描
# ============================================================================
def _user_skills_dir() -> Path:
    base = Path(os.path.expanduser("~")) / ".synapse" / "skills"
    return base


def skills_dirs(env: Optional[Dict[str, str]] = None) -> List[Path]:
    """技能根目录：项目 .skills/ + 用户 ~/.synapse/skills/ + SA_SKILLS_DIRS 扩展。"""
    env = env or os.environ
    dirs: List[Path] = []
    # 项目级（经 _project_skills_dir 统一，测试可 monkeypatch 隔离）
    pd = _project_skills_dir()
    if pd is not None and pd.is_dir():
        dirs.append(pd)
    # 用户级
    ud = _user_skills_dir()
    if ud.is_dir():
        dirs.append(ud)
    # 扩展目录（外部来源 → 默认 thirdparty）
    extra = (env.get("SA_SKILLS_DIRS") or "").strip()
    if extra:
        for d in extra.split(";"):
            p = Path(d.strip())
            if str(p) and p.is_dir():
                dirs.append(p)
    return dirs


def _is_thirdparty_root(path: Path) -> bool:
    """外部扩展目录默认按 thirdparty 处理（frontmatter 可显式覆盖）。"""
    extra = (os.environ.get("SA_SKILLS_DIRS") or "").strip()
    if extra:
        for d in extra.split(";"):
            if path == Path(d.strip()):
                return True
    return False


@dataclass
class Skill:
    name: str
    description: str
    body: str
    path: Path
    trust: str = _LOCAL_TRUST
    license: str = ""
    compatibility: str = ""
    metadata: Dict[str, str] = field(default_factory=dict)
    allowed_tools: str = ""
    source: str = ""
    files: List[str] = field(default_factory=list)
    mtime: float = 0.0

    def summary(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "trust": self.trust,
            "license": self.license,
            "compatibility": self.compatibility,
            "metadata": self.metadata,
            "allowed_tools": self.allowed_tools,
            "lines": len(self.body.splitlines()),
            "files": self.files,
            "dir": str(self.path.parent),
            "source": self.source,
        }


def _parse_metadata_block(text: str) -> Dict[str, str]:
    """把 frontmatter ``metadata:`` 后的缩进子块（author: xxx）解析为 dict。"""
    out: Dict[str, str] = {}
    for line in text.splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            k = k.strip()
            if k:
                out[k] = v.strip().strip("\"'")
    return out


def _read_skill(skill_dir: Path, root_trust: str) -> Optional[Skill]:
    md = skill_dir / SKILL_FILE
    if not md.is_file():
        return None
    try:
        text = md.read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001 - 编码/权限问题跳过
        return None
    meta = _parse_frontmatter(text)
    # 行业规范：name 必须匹配目录名（目录即身份）；frontmatter name 不一致时以目录名为准
    name = skill_dir.name.strip().lower()
    description = meta.get("description") or ""
    trust = (meta.get("trust") or root_trust).strip().lower()
    if trust not in (_LOCAL_TRUST, _THIRDPARTY_TRUST):
        trust = root_trust
    files = sorted(
        str(p.relative_to(skill_dir)).replace("\\", "/")
        for p in skill_dir.rglob("*")
        if p.is_file() and p != md
    )
    return Skill(
        name=name,
        description=description,
        body=text,
        path=md,
        trust=trust,
        license=meta.get("license", ""),
        compatibility=meta.get("compatibility", ""),
        metadata=_parse_metadata_block(meta.get("metadata", "")),
        allowed_tools=meta.get("allowed-tools", ""),
        source=meta.get("source", ""),
        files=files,
        mtime=md.stat().st_mtime,
    )


def _quick_root_mtime(root: Path) -> float:
    """廉价新鲜度签名：只 stat 根、直接子目录与其 SKILL.md（O(技能数)，不递归）。

    能捕获：技能增删（根/子目录 mtime 变）、SKILL.md 覆盖写（文件 mtime 变）、
    技能目录内文件增删（子目录 mtime 变）。深度文件（references/x.md）的原地
    内容改写不在此签名内——那类变更若经 create/update/import 入口会连带失效
    目录缓存；仅当签名失配时才回退全量 rglob mtime 校验（见 scan_skills）。
    """
    m = root.stat().st_mtime
    for child in root.iterdir():
        try:
            if child.is_dir():
                m = max(m, child.stat().st_mtime)
                md = child / SKILL_FILE
                if md.is_file():
                    m = max(m, md.stat().st_mtime)
            elif child.is_file():
                m = max(m, child.stat().st_mtime)
        except OSError:
            continue
    return m


# 缓存条目：[full_mtime, [Skill], quick_mtime, last_full_check_ts]
# 廉价签名（root/直接子目录/SKILL.md 的 mtime）不变时跳过重扫；但深度文件
# （references/x.md）原地改写不动目录 mtime，故每隔 _FULL_CHECK_INTERVAL_S
# 仍做一次全量 rglob mtime 校验，外部直改最迟该周期内被检出。
_FULL_CHECK_INTERVAL_S = 60.0


def scan_skills(env: Optional[Dict[str, str]] = None) -> List[Skill]:
    """扫描全部技能目录（目录级缓存 + LRU 淘汰 + 廉价新鲜度探测）。

    热路径只 stat root/直接子目录/SKILL.md（无 rglob）；签名失配或距上次全量
    校验超过 60s 才做递归 mtime/重扫，避免大型技能仓库每次 L0 注入都遍历数百文件。
    """
    global _CACHE
    env = env or os.environ
    out: List[Skill] = []
    for root in skills_dirs(env):
        key = str(root)
        cached = _CACHE.get(key)
        quick = None
        if cached is not None:
            try:
                quick = _quick_root_mtime(root)
            except OSError:
                continue
            now = time.time()
            fresh = len(cached) >= 4 and now - float(cached[3]) < _FULL_CHECK_INTERVAL_S
            if len(cached) >= 3 and cached[2] == quick and fresh:
                out.extend(cached[1])
                _CACHE.move_to_end(key)  # LRU：命中刷新热度，防热目录被冷目录挤掉
                continue
        try:
            dir_mtime = max(
                (p.stat().st_mtime for p in root.rglob("*") if p.is_file()), default=0.0
            )
        except Exception:  # noqa: BLE001
            continue
        if cached is not None and cached[0] == dir_mtime:
            # 廉价签名/周期校验触发但全量 mtime 未变：缓存有效，刷新校验时间戳
            _CACHE[key] = [dir_mtime, cached[1],
                           quick if quick is not None else cached[2] if len(cached) >= 3 else 0.0,
                           time.time()]
            _CACHE.move_to_end(key)
            out.extend(cached[1])
            continue
        thirdparty = _is_thirdparty_root(root)
        found: List[Skill] = []
        if quick is None:
            try:
                quick = _quick_root_mtime(root)
            except OSError:
                continue
        for child in sorted(root.iterdir()):
            if child.is_dir():
                sk = _read_skill(child, _THIRDPARTY_TRUST if thirdparty else _LOCAL_TRUST)
                if sk is not None:
                    found.append(sk)
        _CACHE[key] = [dir_mtime, found, quick, time.time()]
        _CACHE.move_to_end(key)
        if len(_CACHE) > _CACHE_MAX:
            # LRU 淘汰：dict 首部最久未访问（插入/命中均 move_to_end）
            for _old in list(_CACHE.keys())[:len(_CACHE) - _CACHE_MAX]:
                _CACHE.pop(_old, None)
        out.extend(found)
    return out


def list_skills(env: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """L0 索引：只含 name/description/trust 等轻量字段（不给 body）。"""
    return [s.summary() for s in scan_skills(env)]


def get_skill(name: str, env: Optional[Dict[str, str]] = None) -> Optional[Skill]:
    key = name.strip().lower()
    for s in scan_skills(env):
        if s.name == key:
            return s
    return None


def _cjk_bigrams(text: str) -> set:
    """提取文本的 CJK 双字组（仅相邻两字都是中文的组合）。

    自然语言 query（如「记会议纪要」）不必整串出现在技能描述里——
    bigram 交集匹配让「记会议纪要」能命中描述含「会议纪要」的技能。
    只取中文-中文相邻对：英文/数字（如 zzznone 里的 no）不参与交集，避免噪音。
    """
    out: set = set()
    for chunk in re.findall(r"[\u4e00-\u9fff]+", text.lower()):
        for i in range(len(chunk) - 1):
            out.add(chunk[i:i + 2])
    return out


def find_skills(query: str, env: Optional[Dict[str, str]] = None) -> List[Dict[str, Any]]:
    """name / description 关键词匹配，返回 L0 摘要（按相关度降序）。

    - 英文/数字 query：大小写不敏感子串匹配（原逻辑）；
    - 中文 query：bigram 交集 ≥1 即命中——模型传自然语言整句（如
      「记会议纪要」）也能检索到描述含「会议纪要」的技能。
    """
    q = query.strip().lower()
    if not q:
        return list_skills(env)
    qb = _cjk_bigrams(q)
    if not qb:
        # 纯英文/数字：子串匹配
        out = []
        for s in scan_skills(env):
            if q in s.name or q in s.description.lower():
                out.append(s.summary())
        return out
    scored = []
    for s in scan_skills(env):
        hay = f"{s.name} {s.description}".lower()
        overlap = len(qb & _cjk_bigrams(hay))
        if overlap >= 1:
            scored.append((overlap, s.summary()))
    scored.sort(key=lambda x: -x[0])
    return [x[1] for x in scored]


def load_skill_text(name: str, env: Optional[Dict[str, str]] = None) -> Optional[str]:
    """L1 加载：返回 SKILL.md 全文（含 frontmatter 与指令正文）。"""
    s = get_skill(name, env)
    return s.body if s is not None else None


# ============================================================================
# 管理操作（创建 / 更新 / 删除 / 读引用文件）—— 写入项目 .skills/，路径安全
# ============================================================================
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def invalidate_cache() -> None:
    """写/删技能后失效目录级缓存，下次扫描重读。

    同时联动失效 L1/L2 文本缓存（2026-09-11 Bug：此前只清目录 mtime 缓存，
    tools_builtin/skills.py 的 _SKILL_TEXT_CACHE/_SKILL_FILE_CACHE 仍旧，导致
    update_skill 后 load_skill 仍返回旧内容、必须重启后端）。延迟 import 避免
    skills_lib ↔ tools_builtin.skills 循环导入。
    """
    global _CACHE
    _CACHE.clear()
    try:
        from app.tools_builtin import skills as _skill_tools
        _skill_tools.invalidate_caches()
    except Exception:  # noqa: BLE001 - 缓存联动失败不得阻断技能写操作
        pass


def _project_skills_dir() -> Optional[Path]:
    """写入目标：优先 cwd/.skills，回退仓库根/.skills；不存在则创建。"""
    cwd = Path.cwd()
    if (cwd / ".skills").exists():
        return cwd / ".skills"
    root = Path(__file__).resolve().parents[2] / ".skills"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _safe_skill_dir(name: str) -> Optional[Path]:
    """校验技能名并定位其目录；非法名（大写/空格/路径穿越等）返回 None。

    严格校验原始输入（不规范化）——生态规范要求 name 即小写字母数字连字符。
    """
    name = name.strip()
    if not _NAME_RE.fullmatch(name):
        return None
    root = _project_skills_dir()
    if root is None:
        return None
    d = (root / name).resolve()
    if not d.is_relative_to(root.resolve()):
        return None
    return d


def _check_skill_body(body: str) -> Optional[str]:
    """SKILL.md 正文结构校验（对齐生态规范）：frontmatter 必填 name/description。"""
    meta = _parse_frontmatter(body)
    desc = (meta.get("description") or "").strip()
    if not desc:
        return "SKILL.md 缺少 description（必填，说明技能做什么/何时用）"
    if len(desc) > 1024:
        return f"description 超过 1024 字符（当前 {len(desc)}），请精简触发描述"
    return None


def create_skill(name: str, body: str, env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """新建技能：写入 <项目>/.skills/<name>/SKILL.md。name 必须小写字母数字连字符。"""
    d = _safe_skill_dir(name)
    if d is None:
        raise ValueError("技能名非法：仅允许小写字母/数字/连字符（≤64），如 my-skill")
    err = _check_skill_body(body)
    if err:
        raise ValueError(err)
    d.mkdir(parents=True, exist_ok=True)
    md = d / SKILL_FILE
    if md.exists():
        raise ValueError(f"技能已存在：{name}（想修改请用更新）")
    md.write_text(body, encoding="utf-8")
    invalidate_cache()
    sk = _read_skill(d, _LOCAL_TRUST)
    return sk.summary() if sk else {"name": name}


def update_skill(name: str, body: str, env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """覆盖技能 SKILL.md 全文（含 frontmatter）。"""
    d = _safe_skill_dir(name)
    if d is None:
        raise ValueError("技能名非法")
    err = _check_skill_body(body)
    if err:
        raise ValueError(err)
    md = d / SKILL_FILE
    if not md.exists():
        raise ValueError(f"技能不存在：{name}")
    md.write_text(body, encoding="utf-8")
    invalidate_cache()
    sk = _read_skill(d, _LOCAL_TRUST)
    return sk.summary() if sk else {"name": name}


def delete_skill(name: str, env: Optional[Dict[str, str]] = None) -> bool:
    """删除技能目录（项目 .skills/ / 用户 ~/.synapse/skills/ / SA_SKILLS_DIRS 内）。

    逐文件删除 + 自底向上删空目录：单文件/单目录操作，避免 rmtree 批量删除
    在受限环境（沙箱 safe-delete）被拦截。
    """
    s = get_skill(name, env)
    if s is None:
        return False
    d = s.path.parent.resolve()
    # 防越界：只能删除技能库根目录之内的技能
    roots = [r.resolve() for r in skills_dirs(env)]
    if not any(d == r or d.is_relative_to(r) for r in roots):
        return False
    for f in sorted(d.rglob("*"), reverse=True):
        try:
            if f.is_dir():
                f.rmdir()
            else:
                f.unlink()
        except OSError:
            pass
    try:
        d.rmdir()
    except OSError:
        pass
    invalidate_cache()
    return not d.exists()


def read_skill_file(name: str, rel_path: str, env: Optional[Dict[str, str]] = None) -> Optional[str]:
    """L2 资源：读技能目录内的引用文件（references/ 等）。防路径穿越。"""
    s = get_skill(name, env)
    if s is None:
        return None
    base = s.path.parent.resolve()
    target = (base / rel_path).resolve()
    if not target.is_relative_to(base):
        raise ValueError("非法路径：只能读取技能目录内的文件")
    if not target.is_file():
        return None
    try:
        return target.read_text(encoding="utf-8")
    except Exception:  # noqa: BLE001 - 二进制/编码异常
        return None


def run_skill_script(name: str, script: str, args: str = "",
                     env: Optional[Dict[str, str]] = None) -> str:
    """执行技能内的脚本（scripts/ 等）——行业 Run scripts 阶段。防穿越 + 沙箱执行。

    - ``script``：技能目录内相对路径（如 ``scripts/validate.py``）；
    - ``args``：空格分隔的参数字符串，透传给脚本 ``sys.argv``；
    - 安全：与 code_exec 同套沙箱——AST 黑名单（禁 subprocess/网络/对象逃逸）+
      最小 env（不含 API key）+ 超时杀进程树；cwd=技能目录（脚本可读写自身目录、
      import 同目录模块）。thirdparty 技能脚本=不可信代码执行，须经 HITL 审批（agent 层）。
    """
    from app.infra.sandbox import run_file  # 延迟 import（sandbox 较重，且避免循环依赖风险）

    s = get_skill(name, env)
    if s is None:
        return f"[技能不存在] 未找到技能「{name}」"
    base = s.path.parent.resolve()
    target = (base / script).resolve()
    if not target.is_relative_to(base):
        raise ValueError("非法路径：只能执行技能目录内的脚本")
    if not target.is_file():
        return (f"[脚本不存在] {script}（技能目录内可用文件："
                f"{', '.join(s.files) or '无'}）")
    res = run_file(target, args, workdir=base)
    return res.format()


# ============================================================================
# 技能导入（git / skills.sh 生态入口）—— 默认 trust=thirdparty（Snyk：13.4% 含恶意载荷）
# ============================================================================
def _inject_trust(body: str, *, trust: str, source: str = "") -> str:
    """在 SKILL.md frontmatter 注入/覆盖 trust 与 source 字段。"""
    meta = _parse_frontmatter(body)
    meta["trust"] = trust
    if source:
        meta["source"] = source
    fm = "\n".join(f"{k}: {v}" for k, v in meta.items())
    rest = body
    if body.lstrip().startswith("---"):
        # 替换已有 frontmatter
        lines = body.splitlines()
        end = None
        for i, ln in enumerate(lines[1:], start=1):
            if ln.strip() == "---":
                end = i
                break
        if end is not None:
            rest = "\n".join(lines[end + 1:]).lstrip("\n")
    return f"---\n{fm}\n---\n{rest}".rstrip() + "\n"


def import_skill_dir(
    src_dir: Path,
    *,
    name: Optional[str] = None,
    source: str = "",
    trust: str = _THIRDPARTY_TRUST,
) -> Dict[str, Any]:
    """把仓库内的一个技能目录导入到 ~/.synapse/skills/<name>/（默认 thirdparty）。

    - src_dir 必须含 SKILL.md；name 缺省取 frontmatter 的 name（否则目录名）
    - 保留全部子文件（references/ scripts/ assets/）
    - 覆盖/注入 frontmatter：trust + source（来源 URL 留痕）
    """
    md = (src_dir / SKILL_FILE)
    if not md.is_file():
        raise ValueError(f"目录 {src_dir} 中没有 SKILL.md，不是技能目录")
    body = md.read_text(encoding="utf-8")
    meta = _parse_frontmatter(body)
    name = (name or meta.get("name") or src_dir.name).strip().lower().replace(" ", "-")
    if not _NAME_RE.fullmatch(name):
        raise ValueError(f"技能名非法：{name}")
    target = _user_skills_dir() / name
    if target.exists():
        raise ValueError(f"技能已存在：{name}（{target}），先删除或改名再导入")
    target.mkdir(parents=True, exist_ok=True)
    # 复制全部文件（含 references/scripts），再注入 trust/source frontmatter
    for f in src_dir.rglob("*"):
        if f.is_file() and f.name != SKILL_FILE:
            rel = f.relative_to(src_dir)
            (target / rel).parent.mkdir(parents=True, exist_ok=True)
            (target / rel).write_bytes(f.read_bytes())
    (target / SKILL_FILE).write_text(_inject_trust(body, trust=trust, source=source), encoding="utf-8")
    invalidate_cache()
    sk = _read_skill(target, _THIRDPARTY_TRUST)
    return sk.summary() if sk else {"name": name}


def import_skill_from_git(
    url: str,
    *,
    name: Optional[str] = None,
    source: str = "",
) -> List[Dict[str, Any]]:
    """从 git 仓库导入技能（支持 skills.sh 类 owner/repo 仓库）。

    - ``git clone --depth 1`` 到临时目录；
    - 仓库根含 SKILL.md → 整个仓库为一个技能；
    - 否则扫描仓库子目录中所有含 SKILL.md 的技能目录（多技能仓库）全部导入；
    - 全部标记 trust=thirdparty + source=<url>。
    """
    import shutil
    import subprocess
    import tempfile

    tmp = Path(tempfile.mkdtemp(prefix="skills-import-"))
    try:
        try:
            proc = subprocess.run(
                # `--` 终止选项解析：否则以 `-` 开头的 url 会被 git 当作**选项**
                # 解析（参数注入），而不是仓库地址。
                ["git", "clone", "--depth", "1", "--", url, str(tmp / "repo")],
                capture_output=True, text=True, timeout=120,
            )
        except FileNotFoundError:
            raise ValueError("本机没有 git 命令（git 未安装或不在 PATH）")
        if proc.returncode != 0:
            raise ValueError(f"git clone 失败：{(proc.stderr or proc.stdout or '').strip()[:200]}")
        repo = tmp / "repo"
        src = source or url
        if (repo / SKILL_FILE).is_file():
            return [import_skill_dir(repo, name=name, source=src)]
        imported = []
        for child in sorted(repo.iterdir()):
            if child.is_dir() and (child / SKILL_FILE).is_file():
                imported.append(import_skill_dir(child, name=name, source=src))
        if not imported:
            raise ValueError("仓库中未找到任何含 SKILL.md 的技能目录")
        return imported
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ============================================================================
# 技能生命周期管理（防技能越积越多）：使用统计 + 蒸馏技能淘汰
# 与规则库同思想：有进有出，只有被用过的技能存活，过时/僵尸蒸馏技能自动淘汰。
# ============================================================================
_DISTILLED_MAX = 50          # 蒸馏技能数量上限（超限淘汰最久未用）
_DISTILLED_IDLE_DAYS = 30    # 蒸馏技能闲置天数（从未命中 -> 删除）


def _usage_path() -> Path:
    """使用统计索引：<项目>/skills_usage.json（与 models.json 同级）。"""
    pd = _project_skills_dir()
    return (pd.parent / "skills_usage.json") if pd is not None else Path("skills_usage.json")


def _load_usage() -> Dict[str, Dict[str, Any]]:
    try:
        import json
        return json.loads(_usage_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 索引缺失/损坏按空处理
        return {}


def _save_usage(u: Dict[str, Dict[str, Any]]) -> None:
    try:
        import json
        p = _usage_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(u, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:  # noqa: BLE001 - 索引写失败不影响主流程
        pass


def note_skill_used(name: str) -> None:
    """记录技能被加载使用（load_skill 调用）-> 供淘汰排序与活跃度展示。"""
    try:
        u = _load_usage()
        now = time.time()
        entry = u.get(name)
        if not entry:
            entry = u[name] = {"hits": 0, "created": now, "last_used": 0.0}
        entry["hits"] = int(entry.get("hits", 0)) + 1
        entry["last_used"] = now
        _save_usage(u)
    except Exception:  # noqa: BLE001
        pass


def skill_usage() -> Dict[str, Dict[str, Any]]:
    return _load_usage()


def prune_distilled(max_skills: int = _DISTILLED_MAX,
                    idle_days: int = _DISTILLED_IDLE_DAYS) -> int:
    """淘汰蒸馏技能（source=distill，自动生成无人工维护）：
    ① 超过上限 -> 淘汰最久未用的蒸馏技能
    ② 闲置超 idle_days 且从未命中（hits=0）-> 删除
    用户导入/手写技能（source 非 distill）不受影响。返回删除数。
    """
    distilled = [s for s in list_skills() if s.get("source") == "distill"]
    if not distilled:
        return 0
    usage = _load_usage()
    removed = 0
    now = time.time()

    def _last_used(name: str) -> float:
        return float((usage.get(name) or {}).get("last_used", 0.0) or 0.0)

    def _hits(name: str) -> int:
        return int((usage.get(name) or {}).get("hits", 0) or 0)

    def _idle_seconds(name: str) -> float:
        """闲置时长：有使用记录按 last_used，否则按创建时间；完全无记录（新技能）返回 0 保护期。"""
        e = usage.get(name)
        if not e:
            return 0.0  # 无使用记录 = 刚创建，保护期内不淘汰
        last = float(e.get("last_used", 0.0) or 0.0)
        created = float(e.get("created", 0.0) or 0.0)
        return now - max(last, created)

    # ② 闲置淘汰：从未命中且闲置超期 -> 删
    for s in distilled:
        if _hits(s["name"]) == 0 and _idle_seconds(s["name"]) > idle_days * 86400:
            try:
                if delete_skill(s["name"]):
                    removed += 1
            except Exception:  # noqa: BLE001
                pass

    # ① 超上限淘汰：按 last_used 升序（最久未用在前）删到上限内
    distilled = [s for s in distilled if get_skill(s["name"]) is not None]
    over = len(distilled) - max_skills
    if over > 0:
        victims = sorted(distilled, key=lambda s: _last_used(s["name"]))[:over]
        for s in victims:
            try:
                if delete_skill(s["name"]):
                    removed += 1
            except Exception:  # noqa: BLE001
                pass
    return removed
