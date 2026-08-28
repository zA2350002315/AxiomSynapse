"""离线打包脚本：把项目打成 portable zip（U 盘 / 局域网手动拷贝用）。

用法：python package_for_offline.py
产出：dist/synapse-agent-portable.zip —— 含全部源码 + setup_dev.py + .env.example，
      不含 .venv / .git / .env（密钥）/ 缓存 / 数据库。
公司机器：解压 → python setup_dev.py → 填 .env → python -m app.server
"""
import os
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "dist"
ZIP_NAME = "synapse-agent-portable.zip"

# 排除：环境 / 密钥 / git / 缓存 / 运行时产物 / 临时文件
SKIP_DIRS = {".venv", ".git", "_backup", "__pycache__", ".pytest_cache",
             ".playwright-mcp", "node_modules", "dist", "tmp", ".workbuddy"}
SKIP_EXTS = {".pyc", ".log", ".db", ".png", ".tmp"}
SKIP_FILES = {".env", "memory.db", "synapse_trace.jsonl", "nohup.out"}


def main() -> int:
    OUT_DIR.mkdir(exist_ok=True)
    zip_path = OUT_DIR / ZIP_NAME
    count = 0
    total = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            rel_root = Path(root).relative_to(ROOT)
            for f in files:
                fp = Path(root) / f
                rel = rel_root / f
                if f in SKIP_FILES or fp.suffix in SKIP_EXTS or rel_root.name in SKIP_DIRS:
                    continue
                zf.write(fp, rel.as_posix())
                count += 1
                total += fp.stat().st_size

    size_mb = total / 1024 / 1024
    print(f"✅ 已打包: {zip_path}")
    print(f"   文件数: {count} | 大小: {size_mb:.1f} MB")
    print(f"   不含: .venv / .git / .env（密钥）/ 缓存 / *.db")
    print("\n公司机器三步:")
    print("  1. 解压 zip")
    print("  2. python setup_dev.py   （自动建 venv + 装依赖 + 校验 key）")
    print("  3. .venv\\Scripts\\python.exe -m app.server → http://127.0.0.1:8765")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
