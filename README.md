# webmcp-lint

**结论先说：** WebMCP（让网页给 Chrome 里的 AI 代理注册“工具”的新接口）从 Chrome 147 到 160 改了十几处，**网上大部分教程还在用已经删掉的 `navigator.modelContext`**。Chrome 152 起它是 `undefined`，照着教程写的代码一行不报错地失效；`provideContext()`、`unregisterTool()` 也早删了。本工具只读扫描你的 JS/TS/HTML/Vue/Svelte 项目，挑出过时写法，再体检每个 `registerTool` 工具定义（参数表写错、该让用户确认的操作没标 `consequentialHint`、`readOnlyHint` 拼错之类），每条都给出改法和 Chrome 官方页的锚点链接。

纯 Python 3 标准库，一个文件，不装 Node 也能跑，不改你的文件。

> English: **webmcp-lint** is a read-only, stdlib-only Python 3 linter for WebMCP code. It flags APIs that Chrome removed or renamed between versions 147 and 160 (`navigator.modelContext`, `provideContext`/`clearContext`, `unregisterTool`, `toolparamtitle`, window-level `toolactivated`/`toolcancel`, stringified `executeTool` arguments and `inputSchema`, `tool.window` → `tool.source`, `Tool` objects that no longer serialize, `null` vs `undefined`), and audits `registerTool` definitions (missing name/description/execute, broken `inputSchema`, parameters used in `execute` but not declared, misspelled annotations, risky actions without `consequentialHint`). Every finding links to the matching section of Chrome's official [WebMCP API updates](https://developer.chrome.com/docs/ai/webmcp/updates) page.

```bash
python webmcp_lint.py scan ./src                  # 扫整个项目（默认跳过 node_modules）
python webmcp_lint.py scan ./src --chrome 160     # 按 Chrome 160（2027-01-05 稳定版）判断
python webmcp_lint.py scan ./src --json           # 给 CI 用
python webmcp_lint.py scan ./src --md report.md   # 另存 Markdown 报告
python webmcp_lint.py scan ./src --diff           # 打印两类机械替换的建议改法（不改文件）
python webmcp_lint.py table                       # 按 Chrome 版本的改动对照表
```

退出码：0 没问题（只有提示）；1 有“注意”；2 有“严重”；3 工具出错。CI 里可以 `python webmcp_lint.py scan src || exit 1`。

## 遇到这些情况，多半就是 WebMCP 版本问题

| 现象 / 控制台报错 | 原因 | 规则 |
|---|---|---|
| `TypeError: Cannot read properties of undefined (reading 'registerTool')` | Chrome 152 删除了 `navigator.modelContext` | WM101 |
| 照教程写完，代理里一个工具都看不到，控制台也不报错 | 写了 `if (navigator.modelContext) {...}`，152 起整段被跳过 | WM101 |
| `TypeError: ...provideContext is not a function` | 147 删除了 `provideContext()` / `clearContext()` | WM102 |
| `TypeError: ...unregisterTool is not a function` | 148 删除了 `unregisterTool()`，改用 AbortSignal | WM103 |
| `Uncaught (in promise) ...` 出现在注册工具那一行 | 151 起 `registerTool()` 返回 Promise，没 await/catch | WM105 |
| `ontoolactivated` / `toolcancel` 回调不再触发 | 156 起这两个事件挪到 `document.modelContext` | WM106 |
| `executeTool` 报 `Failed to parse input` | 155 起参数是对象；官方示例用这句报错判断旧版本 | WM107 |
| `SyntaxError: Unexpected token 'o', "[object Object]" is not valid JSON` | 155 起 `getTools()` 返回的 `inputSchema` 已是对象，还在 `JSON.parse` | WM108 |
| 打印工具信息全是 `{}`、复制出来的工具对象是空的 | 160 起 `Tool` 是接口对象，`JSON.stringify`/展开运算符拿不到字段 | WM110 |
| `tool.window` 变成 `undefined` | 160 起改名 `tool.source` | WM109 |
| “有没有 annotations”的判断全反了 | 160 起没填的字段是 `null`，`=== undefined` 判不出来 | WM111 |
| `TypeError: ...waitForToolsUntil is not a function` | 160 才有这个方法，旧版本要写 `?.()` | WM112 |

（前两列里的 `TypeError`、`SyntaxError` 是 V8 的通用报错格式，具体措辞以你的控制台为准；`Failed to parse input` 是官方示例里的原文。）

## 它查什么

**过时 API**（按 `--chrome` 版本判断：已经删掉的标“严重”，以后才删的标“注意”；照官方示例写的兼容兜底只标“提示”，告诉你什么时候能删）

| 规则 | Chrome | 查什么 |
|---|---|---|
| WM101 | 150 弃用 / 152 删除 | `navigator.modelContext`、`'modelContext' in navigator` |
| WM102 | 147 删除 | `provideContext()`、`clearContext()` |
| WM103 | 148 删除 | `unregisterTool()`（`unregisterTool?.()` 兜底算提示） |
| WM104 | 148 删除 | HTML 属性 `toolparamtitle` |
| WM105 | 151 | `registerTool()` 返回的 Promise 没 await、没 `.then/.catch`、也没交给 `Promise.all` 之类 |
| WM106 | 156 | `window.ontoolactivated`、`window.addEventListener('toolcancel', ...)` 等 |
| WM107 | 155 | `executeTool(tool, JSON.stringify(...))` |
| WM108 | 155 | `JSON.parse(tool.inputSchema)` 没先判断 `typeof` |
| WM109 | 160 | `tool.window`（`tool.source ?? tool.window` 算兜底） |
| WM110 | 160 | 对 `getTools()` 的结果 `JSON.stringify(tool)`、`{...tool}`、`structuredClone(tool)` |
| WM111 | 160 | `tool.inputSchema / outputSchema / annotations === undefined` |
| WM112 | 160 | `waitForToolsUntil(...)` 没写 `?.` |

**工具定义体检**（`registerTool({...})` 里的字面量，以及文件里任何同时带 `name` 和 `execute` 的对象，比如 `const tools = [{...}]` 再循环注册）

| 规则 | 查什么 |
|---|---|
| WM201～203 | 缺 `name`（严重）、缺 `description` 或太短、`registerTool` 字面量缺 `execute` |
| WM204 | `inputSchema` 写成字符串或 `JSON.stringify(...)`（注册时要传对象） |
| WM205 | 顶层 `type` 不是 `"object"`、`required` 里的参数在 `properties` 里没定义（严重）、`type: "int"` 这类非 JSON Schema 类型 |
| WM206 | `execute({ keyword, page })` 读了参数，`inputSchema` 却没声明，代理不知道能传 |
| WM207 | 参数全都没写 `description` |
| WM208 | `annotations` 拼错（`readonlyHint` → `readOnlyHint`，浏览器不会认）、不在官方页列出的字段、值不是布尔 |
| WM209 | 名字或说明像下单、支付、转账、退款、删除、发送（中英文都认），却没标 `consequentialHint: true`；或者这类工具标了 `readOnlyHint: true` |
| WM210 | 查询/获取类工具没标 `readOnlyHint`（提示） |
| WM211 | `execute` 里请求了网络，没考虑 `untrustedContentHint`（提示） |
| WM212 | 名字像调试工具（debug / internal / diagnose…），没标 `debugging: true`（提示） |
| WM213 | `execute` 里 `fetch` 了却没用 `signal`，取消后请求还在跑（提示，153 起固定传入） |
| WM214 | 同名工具定义了多次（提示） |
| WM215 | 用了比 `--chrome` 新的字段（如 `--chrome 150` 却写了 `consequentialHint`、`outputSchema`） |

**不查的**：声明式 API（HTML 表单注册工具）除了 `toolparamtitle` 以外都不查，官方更新页没写那部分的属性变化；`executeTool` 的输出是否符合 `outputSchema`（规范还没定，官方建议调用方自己校验）。

示例：`examples/legacy-shop.js`、`examples/legacy-form.html` 是照旧教程写的，`examples/modern-shop.js` 是按官方页改好的写法。报告见 [examples/sample-report.md](examples/sample-report.md)：旧写法 12 个严重、12 个注意，新写法只有 2 条“兜底可删”的提示。

## 按 Chrome 版本迁移（`table` 输出）

依据：Chrome 官方 [WebMCP API updates](https://developer.chrome.com/docs/ai/webmcp/updates)（François Beaufort，2026-11-26 发布，2026-12-10 核对）。WebMCP 是 W3C WebML 社区组的草案，Chrome 里以 origin trial（开源试用）提供。

| Chrome | 改动 | 怎么改 |
|---|---|---|
| [147](https://developer.chrome.com/docs/ai/webmcp/updates#providecontext-clearcontext-removed) | 删除 `provideContext()` / `clearContext()` | 改用 `registerTool()` 逐个注册；“先清空再注册”的写法会被第三方脚本覆盖官方工具 |
| [148](https://developer.chrome.com/docs/ai/webmcp/updates#unregister-tool-signal) | 删除 `unregisterTool()`，`registerTool` 第二个参数收 `{ signal }` | `registerTool(tool, { signal: controller.signal })`，要注销时 `controller.abort()` |
| [148](https://developer.chrome.com/docs/ai/webmcp/updates#toolparamtitle-removed) | 删除 HTML 属性 `toolparamtitle` | 直接删掉 |
| [149](https://developer.chrome.com/docs/ai/webmcp/updates#untrusted-content-hint) | 新增 `annotations.untrustedContentHint` | 工具返回外部或未经核实的数据时标 `true` |
| [150](https://developer.chrome.com/docs/ai/webmcp/updates#navigator-modelcontext-deprecated) | `navigator.modelContext` 弃用 | 改用 `document.modelContext` |
| [151](https://developer.chrome.com/docs/ai/webmcp/updates#registertool-promise) | `registerTool()` 返回 Promise | `await` + `try/catch`；Promise 兑现时工具才对其他文档可见 |
| [152](https://developer.chrome.com/docs/ai/webmcp/updates#navigator-modelcontext-removed) | 删除 `navigator.modelContext` | 只剩 `document.modelContext` |
| [153](https://developer.chrome.com/docs/ai/webmcp/updates#execute-abort-signal) | `execute(input, { signal })` | 把 `signal` 传给 `fetch` 等；注销工具不再自动取消正在跑的调用 |
| [154](https://developer.chrome.com/docs/ai/webmcp/updates#consequential-hint) | 新增 `annotations.consequentialHint` | 订票、转账、删数据这类高风险、不可逆操作标 `true`，代理执行前会先让用户确认 |
| [155](https://developer.chrome.com/docs/ai/webmcp/updates#executetool-input-arguments) | `executeTool()` 参数从 JSON 字符串改成对象 | 直接传对象 |
| [155](https://developer.chrome.com/docs/ai/webmcp/updates#inputschema-type) | `getTools()` 返回的 `inputSchema` 从字符串改成对象 | `typeof s === 'string' ? JSON.parse(s) : s` |
| [156](https://developer.chrome.com/docs/ai/webmcp/updates#ontoolactivated-ontoolcancel) | `toolactivated` / `toolcancel` 从 `window` 挪到 `document.modelContext` | 在 `document.modelContext` 上监听 |
| [156](https://developer.chrome.com/docs/ai/webmcp/updates#debugging-annotation) | 新增 `annotations.debugging` | 开发调试用的工具标 `true`，通用代理会过滤掉 |
| [159](https://developer.chrome.com/docs/ai/webmcp/updates#output-schema) | `registerTool` 支持 `outputSchema` | 声明返回值结构；输出不符时是否报错规范未定，调用方自己校验 |
| [160](https://developer.chrome.com/docs/ai/webmcp/updates#tool-interface) | `getTools()` 返回 `Tool` 接口对象，`window` 改名 `source` | `tool.source ?? tool.window`；空字段是 `null`；`JSON.stringify(tool)` 得到 `"{}"`、`structuredClone(tool)` 会抛错 |
| [160](https://developer.chrome.com/docs/ai/webmcp/updates#waitfortoolsuntil) | 新增 `waitForToolsUntil(promise)` | 单页应用换路由时让代理等工具注册完，最多约 10 秒；旧版本写 `?.()` |

官方页代码注释写明 Chrome 160 于 **2027-01-05** 进稳定版，所以本工具默认按 Chrome 159 判断，160 的改动先标“注意”。

最小的跨版本写法（来自官方页各节示例的组合）：

```js
const modelContext = document.modelContext || navigator.modelContext; // 不再支持 151 以下就去掉后半句
let controller;
async function registerAll(tools) {
  controller?.abort();                      // 148 起用 AbortSignal 注销
  controller = new AbortController();
  const done = Promise.allSettled(tools.map(t =>
    modelContext.registerTool(t, { signal: controller.signal })  // 151 起返回 Promise
  ));
  modelContext.waitForToolsUntil?.(done);   // 160 起才有
  return done;
}
```

## 关于 `--diff`

只打印两类不会改变语义的机械替换：`navigator.modelContext` → `document.modelContext`（同一行已有兼容写法的不动），`window` 上的 `toolactivated`/`toolcancel` → `document.modelContext`（文件里已有官方兼容判断的不动）。`provideContext`、`unregisterTool` 之类要改结构的，按报告里的“改法”手工改。

## 局限

- 这是静态扫描，自带一个够用的 JS 词法器和对象字面量解析器，不是完整的 JS/TS 解析器。工具定义如果是运行时拼出来的（工厂函数、从 JSON 读），只能查到 API 层面的问题。
- 判断“高风险操作”“只读工具”靠名字和说明里的关键词，会有漏报和误报；误报的行加 `// webmcp-lint-disable-line`，或在上一行加 `// webmcp-lint-disable-next-line`，整个文件跳过写 `webmcp-lint-disable-file`。
- 只读文件、不联网、不执行你的代码；超过 2MB 的文件（一般是打包产物）跳过。

## 测试

```bash
python -m unittest discover -s tests
```

MIT License.

## 作者

格里灰丝 · [myagilab.com](https://myagilab.com)：做 AI 落地和业务自动化。有问题欢迎提 Issue。
