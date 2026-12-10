// 2026 年上半年照网上教程写的商城 WebMCP 接入（故意保留过时写法，给 webmcp-lint 演示用）
const tools = [
  {
    name: "searchProducts",
    description: "按关键词搜索商品，返回名称、价格、库存。",
    inputSchema: JSON.stringify({
      type: "object",
      properties: { keyword: { type: "string" } },
    }),
    execute: async ({ keyword, page }) => {
      const r = await fetch(`/api/search?q=${encodeURIComponent(keyword)}&p=${page || 1}`);
      return await r.json();
    },
  },
  {
    name: "placeOrder",
    description: "Place an order and pay with the saved card.",
    inputSchema: {
      type: "object",
      properties: {
        sku: { type: "string", description: "商品编号" },
        qty: { type: "int", description: "数量" },
      },
      required: ["sku", "quantity"],
    },
    annotations: { readonlyHint: false },
    async execute({ sku, qty }) {
      return submitOrder(sku, qty);
    },
  },
];

navigator.modelContext.provideContext({ tools });

function onLogout() {
  navigator.modelContext.unregisterTool("placeOrder");
}

window.addEventListener("toolactivated", (e) => console.log("agent called", e.toolName));

async function listTools() {
  const all = await navigator.modelContext.getTools();
  for (const tool of all) {
    const schema = JSON.parse(tool.inputSchema);
    if (tool.annotations === undefined) console.log("no annotations");
    console.log(JSON.stringify(tool), tool.window, schema);
  }
  const res = await navigator.modelContext.executeTool(all[0], JSON.stringify({ keyword: "茶叶" }));
  return res;
}

navigator.modelContext.registerTool({
  name: "getInternalState",
  description: "Returns internal component state for diagnostics.",
  inputSchema: { type: "object", properties: {} },
  execute: () => window.__state,
});
