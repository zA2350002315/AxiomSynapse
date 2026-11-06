import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "node:path";

/** 后端 AxiomSynapse 服务（python -m app.fastapi_server）默认监听地址 */
const BACKEND = "http://127.0.0.1:8765";

/** 开发期透传给后端的路径前缀：REST / SSE / 生成图 / A2A 卡片 */
const PROXY_PATHS = ["/api", "/generated", "/.well-known", "/a2a", "/ws"];

const proxy = Object.fromEntries(
  PROXY_PATHS.map((p) => [p, { target: BACKEND, changeOrigin: false, ws: p === "/ws" }]),
);

export default defineConfig({
  plugins: [react()],
  define: {
    __APP_VERSION__: JSON.stringify("1.0.0"),
    __APP_BUILD_AT__: JSON.stringify(new Date().toISOString()),
  },
  resolve: {
    alias: { "@": path.resolve(__dirname, "src") },
  },
  server: { port: 5173, strictPort: false, proxy },
  build: {
    // 构建产物直接落到后端静态目录 web/
    // 保留旧页面尚未加载的 chunk；旧资源仅在停机且旧客户端退出后清理。
    outDir: "../web",
    emptyOutDir: false,
    assetsDir: "assets",
    sourcemap: false,
    chunkSizeWarningLimit: 900,
    rollupOptions: {
      output: {
        // 第三方库单独拆 chunk：业务代码频繁变、vendor 稳定，浏览器可长期缓存
        manualChunks: {
          "react-vendor": ["react", "react-dom"],
          markdown: ["react-markdown", "remark-gfm"],
          zustand: ["zustand"],
          lucide: ["lucide-react"],
        },
      },
    },
  },
});
