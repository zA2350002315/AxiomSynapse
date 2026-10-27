export type Theme = "light" | "dark";

export function applyTheme(theme: Theme): Theme {
  document.documentElement.dataset.theme = theme;
  try { localStorage.setItem("synapse_theme", theme); } catch { /* 浏览器可能禁用存储。 */ }
  return theme;
}

export function initializeTheme(): Theme {
  let theme: Theme = "dark";
  try {
    const saved = localStorage.getItem("synapse_theme");
    if (saved === "light" || saved === "dark") theme = saved;
  } catch { /* 使用默认主题。 */ }
  return applyTheme(theme);
}
