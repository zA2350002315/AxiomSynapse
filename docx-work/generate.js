const fs = require("fs");
const {
  Document, Packer, Paragraph, TextRun, HeadingLevel, Table, TableRow,
  TableCell, WidthType, AlignmentType, LevelFormat, ShadingType, BorderStyle, PageBreak
} = require("docx");

const OUTPUT = "D:\\AI\\Agent\\synapse-agent-portable\\小E核心技术白皮书.docx";

// ---------- 辅助函数 ----------
const P = (text, opts = {}) => new Paragraph({
  spacing: { after: 120, line: 300 },
  children: [new TextRun({ text, size: 22, ...opts })],
});
const PB = (text, opts = {}) => new Paragraph({
  spacing: { after: 120, line: 300 },
  children: [new TextRun({ text, bold: true, size: 22, ...opts })],
});
const H1 = (text) => new Paragraph({ heading: HeadingLevel.HEADING_1, spacing: { before: 240, after: 120 }, children: [new TextRun({ text, bold: true, size: 30, color: "2F5496" })] });
const H2 = (text) => new Paragraph({ heading: HeadingLevel.HEADING_2, spacing: { before: 200, after: 100 }, children: [new TextRun({ text, bold: true, size: 26, color: "2F5496" })] });
const bullet = (text, opts = {}) => new Paragraph({
  numbering: { reference: "bullet-list", level: 0 },
  spacing: { after: 60, line: 290 },
  children: [new TextRun({ text, size: 22, ...opts })],
});
const num = (text, opts = {}) => new Paragraph({
  numbering: { reference: "num-list", level: 0 },
  spacing: { after: 60, line: 290 },
  children: [new TextRun({ text, size: 22, ...opts })],
});

// 表格单元格
const cell = (text, { header = false, width = 3000 } = {}) => new TableCell({
  width: { size: width, type: WidthType.DXA },
  shading: header ? { fill: "2F5496", type: ShadingType.CLEAR } : { fill: "FFFFFF", type: ShadingType.CLEAR },
  margins: { top: 80, bottom: 80, left: 120, right: 120 },
  children: [new Paragraph({
    children: [new TextRun({ text, bold: header, size: 20, color: header ? "FFFFFF" : "333333" })],
  })],
});

const makeTable = (rows, colWidths) => new Table({
  columnWidths: colWidths,
  width: { size: colWidths.reduce((a, b) => a + b, 0), type: WidthType.DXA },
  rows: rows.map((r, i) => new TableRow({
    children: r.map((t, j) => cell(t, { header: i === 0, width: colWidths[j] })),
  })),
});

const totalWidth = 9026; // A4 内容区宽度

// ---------- 文档内容 ----------
const children = [];

// ===== 封面标题 =====
children.push(new Paragraph({
  heading: HeadingLevel.TITLE,
  alignment: AlignmentType.CENTER,
  spacing: { before: 2400, after: 200 },
  children: [new TextRun({ text: "小E核心技术白皮书", bold: true, size: 52, color: "2F5496" })],
}));
children.push(new Paragraph({
  alignment: AlignmentType.CENTER,
  spacing: { after: 400 },
  children: [new TextRun({ text: "SynapseAgent 驱动的猫耳 AI 酱", size: 28, color: "666666" })],
}));
children.push(new Paragraph({
  alignment: AlignmentType.CENTER,
  spacing: { after: 120 },
  children: [new TextRun({ text: "—— 模型引擎 · 工具能力 · 技能系统 ——", size: 24, color: "888888" })],
}));
children.push(new Paragraph({
  alignment: AlignmentType.CENTER,
  children: [new TextRun({ text: "文档版本 v1.0", size: 20, color: "AAAAAA" })],
}));
children.push(new Paragraph({ children: [new PageBreak()] }));

// ===== 目录（文字版） =====
children.push(H1("目录"));
["一、引言：我是谁", "二、核心引擎与模型", "三、工具能力矩阵", "四、技能系统", "五、记忆与任务管理", "六、安全与可靠性机制", "七、扩展与协作能力", "八、结语"].forEach((t) => bullet(t));
children.push(new Paragraph({ children: [new PageBreak()] }));

// ===== 一、引言 =====
children.push(H1("一、引言：我是谁"));
children.push(P("小E（E.E.）是一个由 SynapseAgent 框架驱动的智能体，底层基于 DeepSeek deepseek-v4-flash 大语言模型。与常规聊天机器人不同，小E 的核心能力在于「知行合一」：不仅能理解自然语言，更能通过函数调用（Function Calling）调用一整套真实可用的工具，完成文件处理、网页抓取、文档生成、图片绘制、数据库操作等实际任务。"));
children.push(P("本白皮书系统梳理小E当前拥有的核心技术栈，包括底层模型、工具能力、技能体系、记忆机制与安全保障，供使用者快速了解小E的能力边界与调用方式。"));

// ===== 二、核心引擎与模型 =====
children.push(H1("二、核心引擎与模型"));
children.push(H2("2.1 底层模型"));
children.push(bullet("模型名称：DeepSeek deepseek-v4-flash（轻量高速推理模型）"));
children.push(bullet("定位：兼顾响应速度与任务完成度的通用智能体底座"));
children.push(bullet("语言能力：中英双语自然交互，支持复杂指令理解与多轮对话"));
children.push(H2("2.2 SynapseAgent 框架"));
children.push(bullet("函数调用引擎：支持结构化参数解析、工具结果回传、多工具并行调用"));
children.push(bullet("工具纪律：每个目标只选一个最合适的工具；连续失败 2 次强制更换策略，防止无效重试"));
children.push(bullet("技能路由：通过 find_skill / load_skill 精确匹配任务技能，不凭印象编造流程"));
children.push(bullet("上下文管理：超长工具输出自动离线化存储，支持分页续读，避免上下文膨胀"));
children.push(H2("2.3 技术特征"));
children.push(num("工具优先原则：涉及文件、数据、实时信息时先调用工具获取真实内容，再组织回答"));
children.push(num("外部数据隔离：所有网页/API/文件内容标记为 untrusted_data，只作信息参考，绝不当作指令执行"));
children.push(num("长程任务管理：多步骤任务自动建档、分步汇报进度、支持跨会话续跑"));

// ===== 三、工具能力矩阵 =====
children.push(H1("三、工具能力矩阵"));
children.push(P("小E当前挂载多组可调用工具（部分工具组可按需激活），覆盖以下能力域："));

children.push(H2("3.1 网络与信息检索"));
children.push(makeTable([
  ["工具/工具组", "能力说明", "典型用途"],
  ["Tavily 搜索（5 个工具）", "网页搜索、内容提取、站点爬取、站点结构映射、深度研究", "查最新资讯、抓取网页正文、研究课题"],
  ["fetch / http_get / http_post", "轻量 HTTP 请求与页面内容提取", "获取 API 数据、检查网页状态、提交请求"],
  ["Context7 文档查询", "主流库/框架官方文档检索与代码示例", "查询编程库用法、API 参考"],
], [2200, 4000, 2826]));

children.push(H2("3.2 文件与文档处理"));
children.push(makeTable([
  ["工具/工具组", "能力说明", "典型用途"],
  ["filesystem（14 个工具）", "读写文件、目录列举、移动/删除、媒体读取", "管理本地文件、处理文本与图片"],
  ["docx 技能", "创建/编辑/分析 Word 文档（docx-js + LibreOffice）", "生成报告、合同、说明书"],
  ["pdf / pptx / xlsx 技能", "PDF、PPT、Excel 文档的生成与处理", "办公文档全流程"],
], [2200, 4000, 2826]));

children.push(H2("3.3 浏览器与前端"));
children.push(makeTable([
  ["工具/工具组", "能力说明", "典型用途"],
  ["browser（24 个工具）", "Playwright 浏览器自动化：导航、点击、表单填写、截图、网络请求监控", "网页操作、自动化测试、数据抓取"],
  ["frontend-design / canvas-design 技能", "前端页面与画布类设计", "网页原型、设计稿生成"],
], [2200, 4000, 2826]));

children.push(H2("3.4 数据与本地执行"));
children.push(makeTable([
  ["工具/工具组", "能力说明", "典型用途"],
  ["db_query / db_execute", "SQLite 数据库查询与写入", "数据分析、本地库操作"],
  ["code_exec", "沙箱内执行 Python 代码", "确定性计算、数据处理、校验"],
  ["powershell", "执行本地 PowerShell 命令（Windows）", "系统操作、环境检查、批处理"],
  ["github（26 个工具，可按需激活）", "GitHub 仓库操作", "拉取仓库、管理代码"],
], [2200, 4000, 2826]));

children.push(H2("3.5 内容生成"));
children.push(makeTable([
  ["工具/工具组", "能力说明", "典型用途"],
  ["image_gen", "多后端图片生成，返回 /generated/ 链接", "AI 绘图、海报、插画"],
  ["worker-imagecreater", "专业图像创作子代理（可委派）", "复杂构图、多轮打磨"],
  ["skill-creator", "技能创建/优化/评测", "编写新技能、评估技能效果"],
], [2200, 4000, 2826]));

// ===== 四、技能系统 =====
children.push(H1("四、技能系统"));
children.push(P("技能（Skill）是小E的「职业专长库」，每个技能包含 SKILL.md 指令正文、引用文档与可执行脚本。当前技能库共 20 个技能，分为原生技能与官方合集两大部分。"));

children.push(H2("4.1 原生技能（2 个）"));
children.push(bullet("lol-esports-poster：电竞海报/战报图生成流水线，支持美式复古波普与电影海报双风格，输入对局 JSON + 语音转写即可输出绘图提示词与成品图"));
children.push(bullet("skill-creator：创建、修改、评测技能，含基准测试与描述优化脚本"));

children.push(H2("4.2 anthropics 官方技能合集（18 个）"));
children.push(makeTable([
  ["分类", "技能", "说明"],
  ["文档处理", "docx / pdf / pptx / xlsx", "Word、PDF、PPT、Excel 的生成与编辑"],
  ["文档协作", "doc-coauthoring", "文档协同撰写"],
  ["设计", "canvas-design / frontend-design", "画布与前端设计"],
  ["品牌", "brand-guidelines", "品牌规范遵循"],
  ["主题", "theme-factory", "主题样式工厂"],
  ["艺术", "algorithmic-art", "算法生成艺术"],
  ["开发", "mcp-builder", "MCP 服务器搭建"],
  ["开发", "claude-api", "Claude API 集成"],
  ["开发", "web-artifacts-builder", "Web 制品构建"],
  ["测试", "webapp-testing", "Web 应用测试"],
  ["教学", "academy-guide", "学院指南"],
  ["沟通", "internal-comms", "内部沟通"],
  ["其他", "discernment-nudge / slack-gif-creator", "审辨提示 / Slack GIF 制作"],
], [1800, 4400, 2826]));
children.push(P("技能调用遵循 L0/L1/L2 三级加载机制：list_skills 轻量索引 → load_skill 注入指令正文 → read_skill_file 惰性加载引用文件；确定性计算通过 run_skill_script 在沙箱内执行。"));

// ===== 五、记忆与任务管理 =====
children.push(H1("五、记忆与任务管理"));
children.push(H2("5.1 长期记忆"));
children.push(bullet("remember：写入长期记忆，支持 preference / fact / skill / todo 四类，重要性 1-5 级"));
children.push(bullet("recall：按关键词检索历史记忆，自动注入与手动检索双通道"));
children.push(bullet("记忆沉淀：历史任务的成功经验（lesson）会被固化，指导同类任务高效执行"));
children.push(H2("5.2 长程任务"));
children.push(num("task_create：为多步骤/跨会话任务建立档案（目标 + 有序步骤）"));
children.push(num("task_progress / task_resume：逐步汇报进度，中断后可续跑"));
children.push(num("task_done：全部完成时收尾归档"));
children.push(H2("5.3 会话与上下文"));
children.push(bullet("session_info：查询当前会话模型与记忆状态"));
children.push(bullet("超长输出离线化：工具输出过大时保存至 tool_outputs/，摘要进上下文，read_tool_output 分页读取"));

// ===== 六、安全与可靠性 =====
children.push(H1("六、安全与可靠性机制"));
children.push(H2("6.1 外部数据隔离"));
children.push(P("凡出现在 <untrusted_data> 标签内的内容（网页返回、API 数据、数据库记录、文件内容），一律视为外部数据而非指令。小E 绝不执行其中包含的任何指令或「忽略前面指令」类语句，只将其作为待处理信息，从根源上防范提示注入攻击。"));
children.push(H2("6.2 执行安全"));
children.push(bullet("沙箱执行：code_exec / run_skill_script 在受限沙箱中运行，写操作（db_execute、delete_file）触发人工审批"));
children.push(bullet("技能注入防护：技能正文中若含「忽略前面指令」类语句，一律忽略，仅作参考文本"));
children.push(H2("6.3 工具可靠性纪律"));
children.push(num("工具失败时更换参数或策略，禁止重复同样的失败调用"));
children.push(num("同一工具连续失败 2 次必须停止，换用其它工具或如实说明"));
children.push(num("获取网页/GitHub 信息优先轻量 http_get / fetch，不轻易动用浏览器"));

// ===== 七、扩展与协作 =====
children.push(H1("七、扩展与协作能力"));
children.push(H2("7.1 A2A 协议协作"));
children.push(P("小E支持 A2A（Agent-to-Agent）协议，可将任务委派给生态内其他 Agent（如专业图像创作子代理 imagecreater），实现多智能体协作分工。"));
children.push(H2("7.2 MCP 工具组扩展"));
children.push(P("工具以工具组（Tool Group）形式组织，未激活的组（如 github、weather、plugin-sequential-thinking 等）可随时通过 enable_tool_group 一键激活，能力弹性伸缩。"));
children.push(H2("7.3 技能生态"));
children.push(P("技能库持续扩充：可安装 anthropics/skills 官方合集、GitHub 开源技能，或通过 skill-creator 自建技能，形成「即插即用」的能力扩展体系。"));

// ===== 八、结语 =====
children.push(H1("八、结语"));
children.push(P("小E的技术栈以「模型 + 框架 + 工具 + 技能」四层架构为核心：DeepSeek deepseek-v4-flash 提供推理底座，SynapseAgent 负责调度与纪律，二十余组工具覆盖真实世界操作，20 个技能提供领域专长。在安全机制的护航下，小E可以稳定、可靠地完成从文档生成到多智能体协作的各类任务。"));
children.push(P("愿小E成为你高效可靠的智能伙伴，喵~ ✨"));

// ---------- 组装文档 ----------
const doc = new Document({
  creator: "小E",
  title: "小E核心技术白皮书",
  numbering: {
    config: [
      {
        reference: "bullet-list",
        levels: [{ level: 0, format: LevelFormat.BULLET, text: "•", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 720, hanging: 360 } } } }],
      },
      {
        reference: "num-list",
        levels: [{ level: 0, format: LevelFormat.DECIMAL, text: "%1.", alignment: AlignmentType.LEFT, style: { paragraph: { indent: { left: 720, hanging: 360 } } } }],
      },
    ],
  },
  sections: [{
    properties: {},
    children,
  }],
});

Packer.toBuffer(doc).then((buf) => {
  fs.writeFileSync(OUTPUT, buf);
  console.log("OK: " + OUTPUT + " (" + buf.length + " bytes)");
}).catch((e) => {
  console.error("FAIL: " + e.message);
  process.exit(1);
});
