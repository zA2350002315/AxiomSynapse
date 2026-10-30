/* ================= 模型连接预设 =================
   8 个主流厂商 + "自定义"，与后端 models.json 解耦（仅前端常量）。
   选中预设 → 自动填 Base URL / env_key / wire_api，用户只需补 Key。 */

export interface ProviderPreset {
  id: string; // "openai" | "custom" 等；"custom" 表示走自定义
  name: string;
  base_url?: string;
  env_key?: string;
  wire_api: "chat" | "responses" | "anthropic";
  /** 提示文案：去哪拿 Key */
  hint?: string;
}

export const PROVIDER_PRESETS: ProviderPreset[] = [
  {
    id: "volcengine-plan",
    name: "火山方舟 Plan（豆包）",
    base_url: "https://ark.cn-beijing.volces.com/api/plan/v3",
    env_key: "ARK_API_KEY",
    wire_api: "chat",
    hint: "火山方舟控制台 → API Key",
  },
  {
    id: "openrouter",
    name: "OpenRouter",
    base_url: "https://openrouter.ai/api/v1",
    env_key: "OPENROUTER_API_KEY",
    wire_api: "chat",
    hint: "openrouter.ai → Keys",
  },
  {
    id: "deepseek",
    name: "DeepSeek",
    base_url: "https://api.deepseek.com/v1",
    env_key: "DEEPSEEK_API_KEY",
    wire_api: "chat",
    hint: "platform.deepseek.com → API Keys",
  },
  {
    id: "openai",
    name: "OpenAI",
    base_url: "https://api.openai.com/v1",
    env_key: "OPENAI_API_KEY",
    wire_api: "chat",
    hint: "platform.openai.com → API keys",
  },
  {
    id: "anthropic",
    name: "Anthropic",
    base_url: "https://api.anthropic.com",
    env_key: "ANTHROPIC_API_KEY",
    wire_api: "anthropic",
    hint: "console.anthropic.com → Settings → Keys",
  },
  {
    id: "glm",
    name: "智谱 GLM",
    base_url: "https://open.bigmodel.cn/api/paas/v4",
    env_key: "GLM_API_KEY",
    wire_api: "chat",
    hint: "bigmodel.cn → API Key",
  },
  {
    id: "qwen",
    name: "阿里 Qwen",
    base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    env_key: "QWEN_API_KEY",
    wire_api: "chat",
    hint: "dashscope.console.aliyun.com → API-Key",
  },
  {
    id: "ollama",
    name: "Ollama 本地",
    base_url: "http://127.0.0.1:11434/v1",
    env_key: "",
    wire_api: "chat",
    hint: "免 Key，需本地启动 ollama serve",
  },
  {
    id: "custom",
    name: "自定义…",
    wire_api: "chat",
  },
];

export const findPreset = (id: string): ProviderPreset | undefined =>
  PROVIDER_PRESETS.find((p) => p.id === id);

export const parseModelInput = (value: string): string[] =>
  [...new Set(value.split(/[,，\s]+/).map((id) => id.trim()).filter(Boolean))];

export const selectedModels = (manual: string[], discovered: string[], checked: Record<string, boolean>, pending: string): string[] =>
  [...new Set([...manual, ...parseModelInput(pending), ...discovered.filter((model) => checked[model])])];
