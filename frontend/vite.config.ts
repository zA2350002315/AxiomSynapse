import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

/** 后端 SynapseAgent 服务（python -m app.server）默认监听地址 */
const BACKEND = "http://127.0.0.1:8765";

/** 开发期透传给后端的路径前缀：REST / SSE / 生成图 / A2A 卡片 */
const PROXY_PATHS = ["/api", "/generated", "/.well-known", "/a2a"];

const proxy = Object.fromEntries(
  PROXY_PATHS.map((p) => [p, { target: BACKEND, changeOrigin: false, ws: false }]),
);

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, strictPort: false, proxy },
  build: {
    // 构建产物直接落到后端静态目录 web/
    // emptyOutDir=false：保护 web/generated（image_gen 生图落盘目录）不被清空
    outDir: "../web",
    emptyOutDir: false,
    assetsDir: "assets",
    sourcemap: false,
    chunkSizeWarningLimit: 900,
  },
});
