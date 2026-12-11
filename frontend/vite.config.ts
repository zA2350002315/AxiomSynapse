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
 * 清理 ../web/assets 下超过保留窗口（默认 24 小时）且不再被本次构建引用的过期 hash 文件：
 * - 保留当前构建与近期旧版 chunk，确保已打开未刷新的页面仍可懒加载上一版资源；
 * - 防止 emptyOutDir: false 跨天长期累积上百 MB 历史垃圾，且不动 web/ 根目录静态文件。
 */
function pruneStaleWebAssets(): Plugin {
  return {
    name: "prune-stale-web-assets",
    apply: "build",
    writeBundle(options, bundle) {
      if (typeof fs.statSync !== "function" || typeof fs.unlinkSync !== "function") return;
      const outDir = options.dir ? path.resolve(options.dir) : path.resolve(__dirname, "../web");
      const assetsDir = path.join(outDir, "assets");
      if (!fs.existsSync(assetsDir)) return;
      const emitted = new Set<string>();
      for (const fileName of Object.keys(bundle)) {
        const normalized = fileName.replace(/\\/g, "/");
        if (normalized.startsWith("assets/")) {
          emitted.add(normalized.slice("assets/".length));
        }
      }
      if (emitted.size === 0) return;
      const retentionHours = Number(process.env.SA_ASSET_RETENTION_HOURS ?? "24");
      const cutoff = Date.now() - Math.max(0, retentionHours) * 3600_000;
      for (const entry of fs.readdirSync(assetsDir)) {
        if (emitted.has(entry)) continue;
        const full = path.join(assetsDir, entry);
        try {
          const stat = fs.statSync(full);
          if (stat.isFile() && stat.mtimeMs < cutoff) {
            fs.unlinkSync(full);
          }
        } catch {
          // 忽略并发删除或权限异常，不阻断构建
        }
      }
    },
  };
}

export default defineConfig({
  plugins: [react(), pruneStaleWebAssets()],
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
    // 保留 web/ 根目录非 assets 文件，过期的 assets/* hash 文件由 pruneStaleWebAssets 自动清理。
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
