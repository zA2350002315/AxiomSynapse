// AxiomSynapse Electron 壳：拉起本地 Python 后端，等端口就绪后加载 Web 控制台。
// 前端全部走相对路径 /api/*，由 fastapi_server.py 同端口既托管 web/ 静态又提供 API + SPA 回退，
// 因此 Electron 直接 loadURL(http://127.0.0.1:8765) 即可，无需 file:// 代理。
const { app, BrowserWindow, shell } = require("electron");
const { spawn } = require("child_process");
const http = require("http");
const path = require("path");
const fs = require("fs");

const HOST = "127.0.0.1";
const PORT = parseInt(process.env.SA_PORT || "8765", 10);
const APP_URL = `http://${HOST}:${PORT}`;

let backend = null;

// 项目根目录：开发期 electron/ 上一级；打包后后端随 extraResources 放在 resources/backend。
function projectRoot() {
  if (app.isPackaged) return path.join(process.resourcesPath, "app");
  return path.join(__dirname, "..");
}

// 解析 Python 可执行：优先打包后的 synapse.exe，其次仓库 venv，最后系统 python。
function resolveBackend() {
  const bundled = path.join(process.resourcesPath || "", "backend", "synapse.exe");
  if (app.isPackaged && fs.existsSync(bundled)) return { exe: bundled, args: [], cwd: path.dirname(bundled) };

  const venvPy = path.join(projectRoot(), ".venv", "Scripts", "python.exe");
  if (fs.existsSync(venvPy)) return { exe: venvPy, args: ["-m", "app.fastapi_server"], cwd: projectRoot() };

  return { exe: "python", args: ["-m", "app.fastapi_server"], cwd: projectRoot() };
}

function startBackend() {
  const { exe, args, cwd } = resolveBackend();
  const env = Object.assign({}, process.env, {
    SA_PORT: String(PORT),
    SA_HOST: HOST,
    PYTHONIOENCODING: "utf-8",
  });
  console.log(`[electron] spawn backend: ${exe} ${args.join(" ")} (cwd=${cwd})`);
  backend = spawn(exe, args, { env, cwd, stdio: ["ignore", "ignore", "inherit"] });
  backend.on("error", (e) => console.error("[electron] backend spawn error:", e.message));
  backend.on("exit", (code) => console.log(`[electron] backend exited code=${code}`));
}

function waitForPort(onReady) {
  const probe = () => {
    const req = http.get(APP_URL, (res) => {
      res.resume();
      onReady(true);
    });
    req.on("error", () => setTimeout(probe, 400));
    req.setTimeout(900, () => {
      req.destroy();
      setTimeout(probe, 400);
    });
  };
  probe();
}

function createWindow() {
  const win = new BrowserWindow({
    width: 1320,
    height: 880,
    minWidth: 900,
    minHeight: 600,
    show: false,
    backgroundColor: "#0f1722",
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: false,
    },
  });
  win.loadURL(APP_URL);
  win.once("ready-to-show", () => win.show());
  // 外链在系统浏览器打开，避免 Electron 内跳走
  win.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: "deny" };
  });
  win.on("closed", () => {
    if (backend) backend.kill("SIGTERM");
  });
}

app.whenReady().then(() => {
  startBackend();
  waitForPort((ok) => {
    if (ok) createWindow();
  });
});

app.on("window-all-closed", () => {
  if (backend) backend.kill("SIGTERM");
  if (process.platform !== "darwin") app.quit();
});

app.on("before-quit", () => {
  if (backend) backend.kill("SIGTERM");
});
