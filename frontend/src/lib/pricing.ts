/* ================= 模型单价表（¥ / 1K tokens） =================
   把轨迹里的 token 用量估算成金额，对接你最在意的「成本监控」。
   价格取自 DeepSeek 官方 2026-08-17 生效的【峰谷 + 缓存分档】价
   （官方单位为 ¥/M tokens，此处换算为 ¥/1K）。仅作估算参考，非账单。
   · DeepSeek 自动缓存 prompt 前缀，命中 token 价远低于未命中
     （v4-flash 命中价 ≈ 未命中价的 1/30）。
   · 峰谷时段为【北京时间】：
       高峰 9:00–12:00、14:00–18:00，其余为【空闲】。
   estimateCost 会按「缓存命中 / 未命中」拆分输入，避免把命中 token
   全按未命中价高估——这是优化计费的核心。 */

/** 单一计价档：缓存命中 / 缓存未命中 / 输出，单位 ¥/1K tokens */
export interface PriceTier {
  inHit: number; // ¥/1K 缓存命中输入
  inMiss: number; // ¥/1K 缓存未命中输入
  out: number; // ¥/1K 输出
}

export interface PriceInfo {
  known: boolean; // 是否有精确公开价（false = 回退档，金额仅供参考）
  label: string; // 计价依据文案
  idle: PriceTier; // 空闲档
  peak: PriceTier; // 高峰档
}

/** 官方价（¥/M tokens）→ 内部 ¥/1K 换算系数 */
const M = 1 / 1000;

/* ---------- DeepSeek 官方峰谷 + 缓存分档价（2026-08-17 生效） ---------- */

// deepseek-v4-flash：空闲 0.05 / 1.5 / 4.5；高峰 0.10 / 3.0 / 9.0（命中/未命中/输出，¥/M）
const V4_FLASH: { idle: PriceTier; peak: PriceTier } = {
  idle: { inHit: 0.05 * M, inMiss: 1.5 * M, out: 4.5 * M },
  peak: { inHit: 0.1 * M, inMiss: 3.0 * M, out: 9.0 * M },
};

// deepseek-v4-pro：空闲 0.15 / 4.5 / 13.5；高峰 0.30 / 9.0 / 27.0（命中/未命中/输出，¥/M）
const V4_PRO: { idle: PriceTier; peak: PriceTier } = {
  idle: { inHit: 0.15 * M, inMiss: 4.5 * M, out: 13.5 * M },
  peak: { inHit: 0.3 * M, inMiss: 9.0 * M, out: 27.0 * M },
};

// DeepSeek-V3（deepseek-chat）：官方仅有平档、无缓存折扣（命中价=未命中价）
const V3: { idle: PriceTier; peak: PriceTier } = {
  idle: { inHit: 0.001, inMiss: 0.001, out: 0.002 },
  peak: { inHit: 0.001, inMiss: 0.001, out: 0.002 },
};

/** 精确匹配表（模型 id 完全一致） */
const EXACT: Record<string, { idle: PriceTier; peak: PriceTier; label: string; known: boolean }> = {
  "deepseek-v4-flash": { ...V4_FLASH, label: "DeepSeek-V4-Flash 官方峰谷价", known: true },
  "deepseek/deepseek-v4-flash": { ...V4_FLASH, label: "DeepSeek-V4-Flash 官方峰谷价", known: true },
  "deepseek-v4-pro": { ...V4_PRO, label: "DeepSeek-V4-Pro 官方峰谷价", known: true },
  "deepseek/deepseek-v4-pro": { ...V4_PRO, label: "DeepSeek-V4-Pro 官方峰谷价", known: true },
  "deepseek-chat": { ...V3, label: "DeepSeek-V3 档(官方·平档)", known: true },
  "deepseek/deepseek-chat": { ...V3, label: "DeepSeek-V3 档(官方·平档)", known: true },
  "deepseek-v3": { ...V3, label: "DeepSeek-V3 档(官方·平档)", known: true },
  "deepseek/deepseek-v3": { ...V3, label: "DeepSeek-V3 档(官方·平档)", known: true },
};

/** 关键字匹配表（id 包含即命中；DeepSeek 作兜底档） */
const CONTAINS: { key: string; idle: PriceTier; peak: PriceTier; label: string; known: boolean }[] = [
  { key: "deepseek", ...V4_FLASH, label: "DeepSeek 档(估算·按 v4-flash 价)", known: false },
  { key: "gemini", idle: { inHit: 0.0005, inMiss: 0.0005, out: 0.0015 }, peak: { inHit: 0.0005, inMiss: 0.0005, out: 0.0015 }, label: "Gemini 档(估算)", known: false },
  { key: "claude", idle: { inHit: 0.003, inMiss: 0.003, out: 0.015 }, peak: { inHit: 0.003, inMiss: 0.003, out: 0.015 }, label: "Claude 档(估算)", known: false },
  { key: "gpt-4", idle: { inHit: 0.03, inMiss: 0.03, out: 0.06 }, peak: { inHit: 0.03, inMiss: 0.03, out: 0.06 }, label: "GPT-4 档(估算)", known: false },
  { key: "gpt-3.5", idle: { inHit: 0.0015, inMiss: 0.0015, out: 0.002 }, peak: { inHit: 0.0015, inMiss: 0.0015, out: 0.002 }, label: "GPT-3.5 档(估算)", known: false },
  { key: "qwen", idle: { inHit: 0.0005, inMiss: 0.0005, out: 0.001 }, peak: { inHit: 0.0005, inMiss: 0.0005, out: 0.001 }, label: "Qwen 档(估算)", known: false },
  { key: "llama", idle: { inHit: 0.0008, inMiss: 0.0008, out: 0.0012 }, peak: { inHit: 0.0008, inMiss: 0.0008, out: 0.0012 }, label: "Llama 档(估算)", known: false },
];

export function priceFor(model: string | undefined): PriceInfo | null {
  if (!model) return null;
  const m = model.toLowerCase();
  const ex = EXACT[m] || EXACT["deepseek/" + m];
  if (ex) return { known: ex.known, label: ex.label, idle: ex.idle, peak: ex.peak };
  for (const c of CONTAINS) {
    if (m.includes(c.key)) return { known: c.known, label: c.label, idle: c.idle, peak: c.peak };
  }
  // 兜底：任何未匹配模型都给「通用公开估算档」（以 deepseek-v4-flash 价为通用公开价），
  // 让成本卡对所有模型都正常显示金额 + 命中率，不再 ¥0 /「单价未知」。
  return {
    known: false,
    label: `公开估算档 · ${model}`,
    idle: V4_FLASH.idle,
    peak: V4_FLASH.peak,
  };
}

/** 是否处于 DeepSeek 高峰时段（北京时间 9:00–12:00、14:00–18:00，无夏令时） */
export function isPeakHour(now: Date = new Date()): boolean {
  const h = (now.getUTCHours() + 8) % 24; // 北京时间 UTC+8
  return (h >= 9 && h < 12) || (h >= 14 && h < 18);
}

export interface CostEstimate {
  cost: number; // ¥
  known: boolean; // 单价是否精确已知
  label: string; // 计价依据（含峰/谷档）
  peak: boolean; // 是否按高峰档计费
  cached: number; // 缓存命中输入 token 数
  cacheHitRate: number; // 缓存命中率 0..1
  price: { inHit: number; inMiss: number; out: number } | null;
}

/** 估算一轮成本：按缓存命中/未命中拆分输入 + 峰谷分档
 *  @param prompt     输入 token 总数
 *  @param completion 输出 token 数
 *  @param model      模型 id
 *  @param cached     其中命中缓存的输入 token 数（缺失则视为 0，全部按未命中计）
 *  @param now        计费时刻（默认当前），用于判定峰/谷 */
export function estimateCost(
  prompt: number,
  completion: number,
  model: string | undefined,
  cached = 0,
  now: Date = new Date(),
): CostEstimate {
  const p = priceFor(model);
  const peak = isPeakHour(now);
  if (!p) {
    return {
      cost: 0,
      known: false,
      label: "无单价（未匹配模型）",
      peak,
      cached: 0,
      cacheHitRate: 0,
      price: null,
    };
  }
  const tier = peak ? p.peak : p.idle;
  const c = Math.max(0, Math.min(cached, prompt)); // 命中数不超过输入总数
  const miss = Math.max(0, prompt - c);
  const hitRate = prompt > 0 ? c / prompt : 0;
  // 命中按 inHit、未命中按 inMiss、输出按 out（均 ¥/1K）
  const cost = (c / 1000) * tier.inHit + (miss / 1000) * tier.inMiss + (completion / 1000) * tier.out;
  return {
    cost,
    known: p.known,
    label: `${p.label} · ${peak ? "高峰价" : "空闲价"}`,
    peak,
    cached: c,
    cacheHitRate: hitRate,
    price: { inHit: tier.inHit, inMiss: tier.inMiss, out: tier.out },
  };
}

/** 金额格式化：¥ + 4 位小数（成本通常 < 1 元） */
export function fmtCny(n: number): string {
  return "¥" + n.toFixed(4);
}

/** 命中率格式化：整数百分比，如 85% */
export function fmtPct(r: number): string {
  return Math.round(r * 100) + "%";
}
