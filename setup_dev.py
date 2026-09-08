"""AxiomSynapse 一键开发环境恢复脚本（新机器 / 公司电脑用）。

用法：
    python setup_dev.py

流程：建 venv → 装依赖（清华镜像）→ 校验 .env → 跑测试 → 启动服务。
"""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PY = sys.executable


def sh(cmd: list, **kw) -> subprocess.CompletedProcess:
    print(">", " ".join(str(c) for c in cmd))
    return subprocess.run(cmd, **kw)


def main() -> int:
    venv = ROOT / ".venv"
    if os.name == "nt":
        venv_py = venv / "Scripts" / "python.exe"
    else:
        venv_py = venv / "bin" / "python"

    # 1) venv
    if not venv_py.exists():
        print("\n[1/4] 创建虚拟环境 .venv ...")
        sh([PY, "-m", "venv", str(venv)])
    else:
        print("\n[1/4] .venv 已存在，跳过")

    # 2) 依赖（先试默认源，失败换清华镜像）
    print("\n[2/4] 安装依赖（pydantic + mcp + pytest）...")
    r = sh([str(venv_py), "-m", "pip", "install", "-U", "pip", "-q"])
    r = sh([str(venv_py), "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")])
    if r.returncode != 0:
        print("默认源失败，改用清华镜像...")
        sh([str(venv_py), "-m", "pip", "install", "-r", str(ROOT / "requirements.txt"),
            "-i", "https://pypi.tuna.tsinghua.edu.cn/simple", "--timeout", "60"])

    # 3) .env 校验
    env_file = ROOT / ".env"
    print("\n[3/4] 校验 .env ...")
    if not env_file.exists():
        shutil.copy(ROOT / ".env.example", env_file)
        print("已从 .env.example 生成 .env —— 请打开填入 DEEPSEEK_API_KEY 后重跑本脚本")
        print("（没有 API key 也能跑：服务会降级为纯聊天，工具不可用）")
        return 1
    key = ""
    for line in env_file.read_text(encoding="utf-8").splitlines():
        if line.startswith("DEEPSEEK_API_KEY=") and line.split("=", 1)[1].strip():
            key = line.split("=", 1)[1].strip()
    if not key:
        print("⚠ .env 存在但 DEEPSEEK_API_KEY 为空 —— 请填入真实 key")
        return 1
    print("✓ DEEPSEEK_API_KEY 已配置")

    # 4) 测试 + 启动
    print("\n[4/4] 运行测试...")
    r = sh([str(venv_py), "-m", "pytest", "-q"], cwd=ROOT)
    if r.returncode != 0:
        print("⚠ 测试未全过，但仍可启动（eval 需要真实 LLM 耗时较长）")
    print("\n✅ 环境就绪。启动服务：")
    print(f"    {venv_py} -m app.fastapi_server")
    print("    然后浏览器打开 http://127.0.0.1:8765")
    return 0


if __name__ == "__main__":
    sys.exit(main())
