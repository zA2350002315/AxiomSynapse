import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import "./styles/codex-variables.css";
import "./styles/style.css";
import "./styles/extra.css";

// 与 index.html 防 FOUC 脚本一致：启动时确保 data-theme 已写入，
// 避免 CSS 默认暗色（:root 无属性）与 JS 默认浅色判定错配导致的首帧闪烁。
if (!document.documentElement.dataset.theme) {
  const saved = localStorage.getItem("synapse_theme");
  const t =
    saved === "light" || saved === "dark"
      ? saved
      : window.matchMedia?.("(prefers-color-scheme: dark)").matches
        ? "dark"
        : "light";
  document.documentElement.setAttribute("data-theme", t);
}

// PWA：注册轻量 Service Worker（仅离线兜底，不缓存应用代码）
if ("serviceWorker" in navigator && import.meta.env.PROD) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/sw.js").catch(() => {});
  });
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
