import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import "./styles/codex-variables.css";
import "./styles/style.css";
import "./styles/extra.css";

// 强制白色主题（ChatGPT 风格）
document.documentElement.setAttribute("data-theme", "light");
localStorage.setItem("synapse_theme", "light");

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
