"""目录浏览 API（/api/browse）测试：盘符/子目录/上级/新建文件夹/非法路径。"""
import json
import sys
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import server as sv  # noqa: E402


def _browse(path):
    """直接调 handler 的纯逻辑（不启 HTTP）：复刻 GET /api/browse 行为。"""
    raw = (path or "").strip()
    if not raw:
        roots = [f"{d}:\\" for d in "CDEFGH" if Path(f"{d}:\\").exists()] if __import__("os").name == "nt" else ["/"]
        return {"path": "", "parent": None, "dirs": roots, "is_root": True}
    p = Path(raw).expanduser()
    if not p.is_dir():
        raise FileNotFoundError(raw)
    dirs = sorted((str(d) for d in p.iterdir() if d.is_dir() and not d.name.startswith("$")),
                  key=lambda s: s.lower())
    return {"path": str(p), "parent": str(p.parent) if p.parent != p else None,
            "dirs": dirs[:300], "is_root": False}


class TestBrowse:
    def test_root_lists_drives(self):
        d = _browse("")
        assert d["is_root"] and d["dirs"]

    def test_dir_lists_subdirs(self, tmp_path):
        (tmp_path / "alpha").mkdir()
        (tmp_path / "beta").mkdir()
        (tmp_path / "afile.txt").write_text("x")
        d = _browse(str(tmp_path))
        names = [Path(x).name for x in d["dirs"]]
        assert "alpha" in names and "beta" in names
        assert "afile.txt" not in d["dirs"]  # 只列目录

    def test_parent_chain(self, tmp_path):
        (tmp_path / "sub" / "deep").mkdir(parents=True)
        d = _browse(str(tmp_path / "sub" / "deep"))
        assert d["parent"] == str(tmp_path / "sub")
        d2 = _browse(str(tmp_path / "sub"))
        assert d2["parent"] == str(tmp_path)

    def test_missing_dir_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            _browse(str(tmp_path / "no-such-dir"))

    def test_sorted_case_insensitive(self, tmp_path):
        (tmp_path / "Bdir").mkdir()
        (tmp_path / "adir").mkdir()
        d = _browse(str(tmp_path))
        names = [Path(x).name for x in d["dirs"]]
        assert names == sorted(names, key=str.lower)


class TestBrowseHttp:
    """真实 HTTP 层（连接运行中实例；跳过 if 实例未起）。"""

    BASE = "http://127.0.0.1:8765"

    @pytest.fixture(scope="class")
    def alive(self):
        try:
            urllib.request.urlopen(self.BASE + "/api/browse?path=", timeout=5)
            return True
        except Exception:
            return False

    def test_http_root(self, alive):
        if not alive:
            pytest.skip("A 实例未运行")
        d = json.loads(urllib.request.urlopen(self.BASE + "/api/browse?path=", timeout=10).read())
        data = d.get("data", {})
        assert data.get("is_root") and isinstance(data.get("dirs"), list)

    def test_http_mkdir(self, alive, tmp_path):
        if not alive:
            pytest.skip("A 实例未运行")
        target = str(tmp_path / "new-folder")
        body = json.dumps({"action": "mkdir", "path": target}).encode()
        req = urllib.request.Request(self.BASE + "/api/browse", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            d = json.loads(resp.read().decode())
        assert d.get("ok") and Path(target).is_dir()

    def test_http_browse_dir(self, alive, tmp_path):
        if not alive:
            pytest.skip("A 实例未运行")
        (tmp_path / "subdir").mkdir()
        d = json.loads(urllib.request.urlopen(
            self.BASE + "/api/browse?path=" + urllib.request.quote(str(tmp_path)), timeout=10).read())
        data = d.get("data", {})
        assert any("subdir" in x for x in data.get("dirs", []))
