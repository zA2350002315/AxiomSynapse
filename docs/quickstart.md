# AxiomSynapse 快速开始

需要 Python 3.11 或更高版本。先运行离线演示可以检查程序复用流程，不需要模型 API Key。

## 1. 克隆并安装

```bash
git clone https://github.com/zA2350002315/AxiomSynapse.git
cd AxiomSynapse
python -m venv .venv
```

激活虚拟环境：

```powershell
# Windows PowerShell
.\.venv\Scripts\Activate.ps1
```

```bash
# macOS / Linux
source .venv/bin/activate
```

安装锁定依赖并安装项目：

```bash
python -m pip install --require-hashes -r requirements-lock.txt
python -m pip install --no-deps -e .
```

## 2. 运行离线演示

```bash
python scripts/run_golden.py --demo
```

演示会在临时目录运行首次任务、保存程序、复用程序和输入变化后的失效处理。使用脚本模型，只验证流程，不代表真实模型的质量或速度。

运行 9 个合成任务的完整机制回归：

```bash
python scripts/run_golden.py --offline --extended --min-pass 1
```

## 3. 配置模型并启动 Web 服务

复制环境模板：

```powershell
# Windows PowerShell
Copy-Item .env.example .env
```

```bash
# macOS / Linux
cp .env.example .env
```

在 `.env` 中填写一个模型服务商的 API Key，然后启动：

```bash
python -m app.fastapi_server
```

打开 <http://127.0.0.1:8765>，进入「设置 → 模型」添加服务商和模型。真实模型调用可能产生费用。

## 4. 使用命令行

完成模型配置后，可不启动 Web 服务，直接使用 CLI：

```bash
ax "检查当前项目的依赖并指出高风险项"
ax --list-sessions
ax --session cli-12345678 "继续上次的任务"
```

不带消息运行 `ax` 会进入交互模式。输入 `/help` 查看会话和工作目录命令；工具审批会逐项询问，运行中按 `Ctrl+C` 中止。

需要真实模型评测时，运行 `python scripts/run_golden.py --extended --min-pass 0.8`。它会调用已配置模型并产生费用；离线演示与真实模型评测的结果不可混为一谈。
