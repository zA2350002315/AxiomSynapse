import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import fs from "node:fs";
import path from "node:path";

/** 后端 AxiomSynapse 服务（python -m app.fastapi_server）默认监听地址 */
const BACKEND = "http://127.0.0.1:8765";

/** 开发期透传给后端的路径前缀：REST / SSE / 生成图 / A2A 卡片 */
const PROXY_PATHS = ["/api", "/generated", "/.well-known", "/a2a", "/ws"];

const proxy = Object.fromEntries(
  PROXY_PATHS.map((p) => [p, { target: BACKEND, changeOrigin: false, ws: p === "/ws" }]),
);

/**
 * 清理旧构建产物：emptyOutDir=false 保护了 web/generated，但也导致每次
 * 构建的 hash 文件永远不删，web/assets 会无限膨胀。
 *
 * 用 writeBundle 钩子（而非 closeBundle + 读 index.html）：bundle 对象包含
 * 本次构建的全部产物（含懒加载 chunk），不会误删动态导入的 SettingsModal、
 * ConnectionModal、ProgramsPanel 等独立 chunk。
 */
function cleanOldAssets(): Plugin {
  return {
    name: "clean-old-assets",
    writeBundle(_options, bundle) {
      // 本次构建生成的全部文件名（含懒加载 chunk），key 为相对 outDir 的路径
      const keep = new Set(Object.keys(bundle).map((k) => path.basename(k)));
      const webDir = path.resolve(__dirname, "../web");
      const assetsDir = path.join(webDir, "assets");
      if (!fs.existsSync(assetsDir)) return;
      let removed = 0;
      for (const f of fs.readdirSync(assetsDir)) {
        // 只清理 js/css 构建产物，不动 generated 等其他资源
        if (!/\.(js|css)$/.test(f)) continue;
        if (!keep.has(f)) {
          fs.unlinkSync(path.join(assetsDir, f));
          removed++;
        }
      }
      if (removed > 0) console.log(`[clean-old-assets] removed ${removed} stale asset(s)`);
    },
  };
}

export default defineConfig({
  plugins: [react(), cleanOldAssets()],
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
    // emptyOutDir=false：保护 web/generated（image_gen 生图落盘目录）不被清空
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
