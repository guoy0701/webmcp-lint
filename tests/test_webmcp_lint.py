# -*- coding: utf-8 -*-
"""webmcp-lint 测试：python -m unittest discover -s tests"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import webmcp_lint as wl  # noqa: E402


def lint(code, name="a.js", chrome=wl.DEFAULT_CHROME):
    lin = wl.Linter(chrome)
    lin.lint_text(name, code)
    return lin


def rules(lin, sev=None):
    return sorted(f.rule for f in lin.findings if sev is None or f.sev == sev)


class LexTest(unittest.TestCase):
    def test_strings_comments_regex_template(self):
        src = 'const a = "x//y"; /* navigator.modelContext */ const r = /a\\/b[/]/g; const t = `${ {a:1}.a } }`;'
        toks, comments = wl.lex(src)
        kinds = [t.k for t in toks]
        self.assertIn("re", kinds)
        self.assertIn("tpl", kinds)
        self.assertEqual(len(comments), 1)

    def test_division_not_regex(self):
        toks, _ = wl.lex("a = b / c / d;")
        self.assertNotIn("re", [t.k for t in toks])

    def test_parse_object_shapes(self):
        src = '({ name: "x", n: -1, ok: true, arr: ["a", 2], nested: {k: null}, async execute({a}) { return {b:1} }, ' \
              'f: (x) => x + 1, [computed]: 1, short, ...rest, "q k": `t` })'
        toks, _ = wl.lex(src)
        obj, _ = wl.parse_object(toks, 1, src)
        it = obj.items
        self.assertEqual(it["name"], "x")
        self.assertEqual(it["n"], -1)
        self.assertIs(it["ok"], True)
        self.assertEqual(it["arr"], ["a", 2])
        self.assertIsNone(it["nested"].items["k"])
        self.assertEqual(it["execute"].kind, "method")
        self.assertEqual(it["f"].kind, "func")
        self.assertEqual(it["short"].kind, "ref")
        self.assertEqual(it["q k"], "t")
        self.assertTrue(obj.spread)

    def test_destructured_params(self):
        self.assertEqual(wl.destructured_params("async ({ url, priority = 'auto', a: b, ...r }, { signal }) => 1"),
                         ["url", "priority", "a"])
        self.assertEqual(wl.destructured_params("execute({ city }) { }"), ["city"])
        self.assertIsNone(wl.destructured_params("() => 1"))


class ApiRuleTest(unittest.TestCase):
    def test_navigator_removed(self):
        lin = lint("navigator.modelContext.registerTool(t).catch(console.error);")
        self.assertEqual(rules(lin), ["WM101"])
        self.assertEqual(lin.findings[0].sev, "error")
        self.assertEqual(rules(lint("navigator.modelContext.getTools()", chrome=151), "warn"), ["WM101"])

    def test_navigator_fallback_is_info(self):
        lin = lint("const mc = document.modelContext || navigator.modelContext;")
        self.assertEqual([(f.rule, f.sev) for f in lin.findings], [("WM101", "info")])

    def test_comment_ignored(self):
        self.assertEqual(rules(lint("// navigator.modelContext.provideContext({})\nconst x = document.modelContext;")), [])

    def test_disable_markers(self):
        code = "navigator.modelContext.getTools(); // webmcp-lint-disable-line\n" \
               "// webmcp-lint-disable-next-line\nnavigator.modelContext.getTools();\n"
        self.assertEqual(rules(lint(code)), [])

    def test_provide_clear_unregister(self):
        lin = lint("const m = document.modelContext; m.provideContext({tools}); m.clearContext(); m.unregisterTool('a');")
        self.assertEqual(rules(lin), ["WM102", "WM102", "WM103"])
        lin = lint("document.modelContext.unregisterTool?.(t.name); c.abort();")
        self.assertEqual([(f.rule, f.sev) for f in lin.findings], [("WM103", "info")])

    def test_toolparamtitle(self):
        lin = lint('<form><input name="a" toolparamtitle="x"></form>', "f.html")
        self.assertEqual(rules(lin), ["WM104"])

    def test_register_promise(self):
        self.assertEqual(rules(lint("document.modelContext.registerTool(t);"), "warn"), ["WM105"])
        for ok in ("await document.modelContext.registerTool(t);",
                   "const p = document.modelContext.registerTool(t);",
                   "document.modelContext.registerTool(t).then(f);",
                   "Promise.all(ts.map(t => document.modelContext.registerTool(t)));",
                   "return mc.registerTool(t, { signal });"):
            self.assertNotIn("WM105", rules(lint(ok)), ok)
        self.assertNotIn("WM105", rules(lint("document.modelContext.registerTool(t);", chrome=150)))

    def test_events_moved(self):
        lin = lint("window.addEventListener('toolactivated', f); window.ontoolcancel = g; const m = document.modelContext;")
        self.assertEqual(rules(lin, "error"), ["WM106", "WM106"])
        compat = ("const targetFor = (type, l) => (`on${type}` in (document.modelContext ?? {}) ? document.modelContext : window)"
                  ".addEventListener(type, l);\ntargetFor('toolactivated', f);")
        self.assertEqual(rules(lint(compat), "error"), [])
        self.assertEqual(rules(lint("document.modelContext.addEventListener('toolcancel', f);")), [])

    def test_execute_tool_string(self):
        self.assertEqual(rules(lint("await document.modelContext.executeTool(t, JSON.stringify({a: 1}));")), ["WM107"])
        self.assertEqual(rules(lint("await document.modelContext.executeTool(t, {a: 1});")), [])

    def test_inputschema_parse(self):
        self.assertEqual(rules(lint("const [t] = await document.modelContext.getTools(); JSON.parse(t.inputSchema);"),
                               "error"), ["WM108"])
        ok = "const [tool] = await document.modelContext.getTools();\n" \
             "const s = typeof tool.inputSchema === 'string' ? JSON.parse(tool.inputSchema) : tool.inputSchema;"
        self.assertEqual(rules(lint(ok), "error"), [])

    def test_tool_interface_160(self):
        code = ("const tools = await document.modelContext.getTools();\nfor (const tool of tools) {\n"
                " use(tool.window); JSON.stringify(tool); const c = {...tool}; structuredClone(tool);\n"
                " if (tool.outputSchema === undefined) {}\n if (tool.annotations == null) {}\n}")
        lin = lint(code)
        self.assertEqual(rules(lin), ["WM109", "WM110", "WM110", "WM110", "WM111"])
        self.assertTrue(all(f.sev == "warn" for f in lin.findings))
        self.assertTrue(all(f.sev == "error" for f in lint(code, chrome=160).findings))
        self.assertEqual(rules(lint("const s = tool.source ?? tool.window; document.modelContext;")), [])

    def test_wait_for_tools(self):
        self.assertEqual(rules(lint("document.modelContext.waitForToolsUntil(p);")), ["WM112"])
        self.assertEqual(rules(lint("document.modelContext.waitForToolsUntil?.(p);")), [])
        self.assertEqual(rules(lint("document.modelContext.waitForToolsUntil(p);", chrome=160)), [])

    def test_html_script_only_json_ignored(self):
        html = ('<script type="application/ld+json">{"a": "navigator.modelContext"}</script>\n'
                '<script>document.modelContext;</script>')
        self.assertEqual(rules(lint(html, "p.html")), [])

    def test_unrelated_file_skipped(self):
        lin = lint("const x = { name: 'a', execute() { fetch('/x') } };")
        self.assertEqual(lin.webmcp_files, 0)
        self.assertEqual(lin.findings, [])


class ToolDefTest(unittest.TestCase):
    def reg(self, body, chrome=wl.DEFAULT_CHROME):
        return lint("await document.modelContext.registerTool(%s);" % body, chrome=chrome)

    def test_good_tool_clean(self):
        lin = self.reg("""{
          name: "getWeather", description: "Returns the current weather for a city.",
          inputSchema: { type: "object", properties: { city: { type: "string", description: "city" } }, required: ["city"] },
          outputSchema: { type: "object", properties: { t: { type: "number" } }, required: ["t"] },
          annotations: { readOnlyHint: true },
          async execute({ city }, { signal }) { return (await fetch('/w?c=' + city, { signal })).json(); }
        }""")
        self.assertEqual(rules(lin, "error") + rules(lin, "warn"), [])

    def test_missing_fields(self):
        lin = self.reg("{ inputSchema: { type: 'object', properties: {} } }")
        self.assertEqual(rules(lin), ["WM201", "WM202", "WM203"])

    def test_schema_problems(self):
        lin = self.reg("""{ name: "a_b", description: "does something useful",
          inputSchema: { type: "array", properties: { x: { type: "int" } }, required: ["x", "y"] },
          execute: ({ x, z }) => x }""")
        r = rules(lin)
        self.assertIn("WM205", r)
        self.assertEqual(sum(1 for f in lin.findings if f.rule == "WM205" and f.sev == "error"), 1)
        self.assertIn("WM206", r)  # z 不在 properties

    def test_string_schema(self):
        self.assertIn("WM204", rules(self.reg("{ name: 'a', description: 'aaaaaaaaaaaa', inputSchema: '{\"type\":\"object\"}', execute() {} }")))
        self.assertIn("WM204", rules(self.reg("{ name: 'a', description: 'aaaaaaaaaaaa', inputSchema: JSON.stringify(s), execute() {} }")))

    def test_params_without_schema(self):
        self.assertIn("WM206", rules(self.reg("{ name: 'a', description: 'aaaaaaaaaaaa', execute: async ({ q }) => q }")))

    def test_annotations(self):
        lin = self.reg("{ name: 'a', description: 'aaaaaaaaaaaa', annotations: { readonlyHint: true, foo: 1, debugging: 'yes' }, execute() {} }")
        msgs = [(f.rule, f.sev) for f in lin.findings if f.rule == "WM208"]
        self.assertIn(("WM208", "warn"), msgs)   # readonlyHint 拼错
        self.assertIn(("WM208", "info"), msgs)   # foo 不认识
        self.assertEqual(sum(1 for m in msgs if m == ("WM208", "warn")), 2)  # 再加 debugging 非布尔
        old = self.reg("{ name: 'a', description: 'aaaaaaaaaaaa', annotations: { consequentialHint: true }, execute() {} }", chrome=150)
        self.assertIn("WM215", rules(old))

    def test_consequential(self):
        lin = self.reg("{ name: 'book_flight', description: 'Book a flight for the user.', execute() {} }")
        self.assertIn("WM209", rules(lin, "warn"))
        ok = self.reg("{ name: 'book_flight', description: 'Book a flight for the user.', annotations: { readOnlyHint: false, consequentialHint: true }, execute() {} }")
        self.assertNotIn("WM209", rules(ok))
        cn = self.reg("{ name: 'refund', description: '给订单办理退款，钱原路退回', execute() {} }")
        self.assertIn("WM209", rules(cn))
        conflict = self.reg("{ name: 'deleteNote', description: 'Delete a note forever.', annotations: { readOnlyHint: true }, execute() {} }")
        self.assertEqual(sum(1 for f in conflict.findings if f.rule == "WM209"), 2)
        # 只读名字不算风险
        self.assertNotIn("WM209", rules(self.reg("{ name: 'getOrders', description: 'List the user orders.', execute() {} }")))
        self.assertNotIn("WM209", rules(self.reg("{ name: 'signalStrength', description: 'Shows signal strength.', execute() {} }")))

    def test_hints(self):
        lin = self.reg("{ name: 'fetch_page', description: 'Fetch the text content of a URL.', execute: async ({ url }) => (await fetch(url)).text() , inputSchema: {type:'object', properties: {url: {type: 'string', description: 'u'}}} }")
        r = rules(lin)
        self.assertIn("WM211", r)
        self.assertIn("WM213", r)
        self.assertIn("WM210", r)
        dbg = self.reg("{ name: 'getInternalState', description: 'Returns internal state for diagnostics.', execute() {} }")
        self.assertIn("WM212", rules(dbg))

    def test_tool_array_and_reference(self):
        code = """const tools = [
          { name: "placeOrder", description: "Place an order and pay.", execute: async ({ sku }) => buy(sku) },
        ];
        for (const t of tools) await document.modelContext.registerTool(t);"""
        lin = lint(code)
        self.assertEqual(len(lin.tools), 1)
        self.assertIn("WM209", rules(lin))
        self.assertIn("WM206", rules(lin))

    def test_short_chinese_description_ok(self):
        lin = self.reg("{ name: 'a', description: '预订餐厅桌位', execute() {} }")
        self.assertNotIn("WM202", rules(lin))


class CliTest(unittest.TestCase):
    def run_cli(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = wl.main(list(argv))
        return code, buf.getvalue()

    def test_examples(self):
        ex = os.path.join(ROOT, "examples")
        code, out = self.run_cli("scan", ex, "--json")
        self.assertEqual(code, 2)
        data = json.loads(out)
        self.assertEqual(data["files"], 3)
        self.assertGreaterEqual(data["summary"]["error"], 10)
        modern = [f for f in data["findings"] if f["file"].endswith("modern-shop.js") and f["severity"] != "info"]
        self.assertEqual(modern, [])
        for f in data["findings"]:
            if "doc" in f:
                self.assertTrue(f["doc"].startswith(wl.DOC + "#"))

    def test_modern_exit_zero(self):
        code, out = self.run_cli("scan", os.path.join(ROOT, "examples", "modern-shop.js"))
        self.assertEqual(code, 0)
        self.assertIn("按 Chrome 159", out)

    def test_table_and_md(self):
        code, out = self.run_cli("table")
        self.assertEqual(code, 0)
        self.assertIn("Chrome 152", out)
        code, out = self.run_cli("table", "--md")
        self.assertIn("#navigator-modelcontext-removed", out)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "r.md")
            self.run_cli("scan", os.path.join(ROOT, "examples", "legacy-form.html"), "--md", p)
            with open(p, encoding="utf-8") as fh:
                self.assertIn("| 严重 |", fh.read())

    def test_diff(self):
        code, out = self.run_cli("scan", os.path.join(ROOT, "examples", "legacy-shop.js"), "--diff", "--no-info")
        self.assertIn("+document.modelContext.addEventListener(\"toolactivated\"", out)
        self.assertIn("-navigator.modelContext.provideContext", out)

    def test_missing_path(self):
        self.assertEqual(self.run_cli("scan", "/no/such/path")[0], 3)

    def test_skip_vendor_and_unknown_encoding(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "node_modules", "x"))
            with open(os.path.join(d, "node_modules", "x", "i.js"), "w") as fh:
                fh.write("navigator.modelContext.provideContext({})")
            with open(os.path.join(d, "app.ts"), "w", encoding="gb18030") as fh:
                fh.write("// 中文注释\nconst m = document.modelContext;")
            lin, skipped, _ = wl.run_scan([d])
            self.assertEqual(lin.files, 1)
            self.assertEqual(lin.findings, [])
            lin, _, _ = wl.run_scan([d], include_vendor=True)
            self.assertEqual(lin.files, 2)


if __name__ == "__main__":
    unittest.main()
