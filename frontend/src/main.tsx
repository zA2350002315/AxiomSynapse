import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import "./styles/style.css";
import "./styles/extra.css";
import "./styles/codex-variables.css";
import "./styles/ui-polish.css";
import "./styles/task-workspace.css";
import { initializeTheme } from "./lib/theme";

initializeTheme();

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.getRegistrations().then((regs) => {
    regs.forEach((r) => { void r.unregister(); });
  }).catch(() => {});
}
if ("caches" in window) {
  caches.keys().then((keys) => {
    keys.filter((k) => k.startsWith("synapse-offline")).forEach((k) => { void caches.delete(k); });
  }).catch(() => {});
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);
