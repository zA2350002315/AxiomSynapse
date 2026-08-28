// 最小 preload：当前 Web 控制台不依赖 Node API，仅做上下文桥接占位。
// 若后续需要 Electron 原生能力（打开文件对话框、系统托盘等），在此安全暴露 ipc 接口。
const { contextBridge } = require("electron");
contextBridge.exposeInMainWorld("synapseDesktop", {
  isElectron: true,
  version: require("./package.json").version,
});
