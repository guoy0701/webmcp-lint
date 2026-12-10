// 按 Chrome 官方 WebMCP updates 页（截至 Chrome 160）改好的写法，webmcp-lint 应该只报提示或不报
const modelContext = document.modelContext || navigator.modelContext;
let controller;

const searchProducts = {
  name: "searchProducts",
  description: "按关键词搜索商品，返回名称、价格、库存。",
  inputSchema: {
    type: "object",
    properties: {
      keyword: { type: "string", description: "搜索关键词" },
      page: { type: "integer", description: "页码，从 1 开始" },
    },
    required: ["keyword"],
  },
  annotations: { readOnlyHint: true, untrustedContentHint: false },
  execute: async ({ keyword, page }, { signal }) => {
    const r = await fetch(`/api/search?q=${encodeURIComponent(keyword)}&p=${page || 1}`, { signal });
    return await r.json();
  },
};

const placeOrder = {
  name: "placeOrder",
  description: "Place an order and pay with the saved card.",
  inputSchema: {
    type: "object",
    properties: {
      sku: { type: "string", description: "商品编号" },
      qty: { type: "integer", description: "数量" },
    },
    required: ["sku", "qty"],
  },
  annotations: { readOnlyHint: false, consequentialHint: true },
  async execute({ sku, qty }) {
    return submitOrder(sku, qty);
  },
};

async function onRouteChange() {
  controller?.abort();
  controller = new AbortController();
  const done = Promise.allSettled([searchProducts, placeOrder].map(tool =>
    modelContext.registerTool(tool, { signal: controller.signal })
  ));
  modelContext.waitForToolsUntil?.(done);
}

const targetFor = (type, listener, options) =>
  (`on${type}` in (document.modelContext ?? {}) ? document.modelContext : window)
    .addEventListener(type, listener, options);
targetFor("toolactivated", ({ toolName }) => console.log(toolName));

async function listTools() {
  const tools = await modelContext.getTools();
  for (const tool of tools) {
    const source = tool.source ?? tool.window;
    const inputSchema =
      typeof tool.inputSchema === "string" ? JSON.parse(tool.inputSchema) : tool.inputSchema;
    const annotations = tool.annotations ?? null;
    console.log(tool.name, source, inputSchema, annotations);
  }
}
