# -*- coding: utf-8 -*-
"""webmcp-lint：扫 JS/TS/HTML 里过时的 WebMCP 写法，并体检 registerTool 的工具定义。

唯一依据：Chrome 官方《WebMCP API updates》
https://developer.chrome.com/docs/ai/webmcp/updates （2026-11-26 发布，2026-12-10 核对）

纯 Python 标准库，只读，不改文件（--diff 只打印建议改法）。
"""
import argparse
import bisect
import difflib
import json
import os
import re
import sys

__version__ = "0.1.0"

DOC = "https://developer.chrome.com/docs/ai/webmcp/updates"
CHECKED = "2026-12-10"
DEFAULT_CHROME = 159  # 2026-12-10 时的稳定版；官方页写 Chrome 160 于 2027-01-05 进稳定版

JS_EXT = {".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx"}
HTML_EXT = {".html", ".htm", ".vue", ".svelte", ".astro"}
SKIP_DIRS = {"node_modules", ".git", ".hg", ".svn", "bower_components", ".next", ".nuxt",
             ".svelte-kit", ".turbo", ".cache", "__pycache__", ".venv", "venv"}
MAX_BYTES = 2 * 1024 * 1024

SEV_ORDER = {"error": 3, "warn": 2, "info": 1}
SEV_CN = {"error": "严重", "warn": "注意", "info": "提示"}

# 官方页的版本对照（table 子命令输出，也给各条规则引用）
TIMELINE = [
    (147, "providecontext-clearcontext-removed", "删除 provideContext() / clearContext()",
     "改用 registerTool() 逐个注册；“先清空再注册”的写法会被第三方脚本覆盖官方工具"),
    (148, "unregister-tool-signal", "删除 unregisterTool()，registerTool 第二个参数收 { signal }",
     "registerTool(tool, { signal: controller.signal })，要注销时 controller.abort()"),
    (148, "toolparamtitle-removed", "删除 HTML 属性 toolparamtitle",
     "生成的 JSON Schema 里不再有 title，直接删掉这个属性"),
    (149, "untrusted-content-hint", "ToolAnnotations 新增 untrustedContentHint",
     "工具返回外部或未经核实的数据时标 true"),
    (150, "navigator-modelcontext-deprecated", "navigator.modelContext 弃用",
     "改用 document.modelContext"),
    (151, "registertool-promise", "registerTool() 返回 Promise",
     "await 它并 try/catch，Promise 兑现时工具才对其他文档可见"),
    (152, "navigator-modelcontext-removed", "删除 navigator.modelContext",
     "只剩 document.modelContext"),
    (153, "execute-abort-signal", "execute 第二个参数固定带 { signal }",
     "execute(input, { signal })，把 signal 传给 fetch 等长任务；注销工具不再自动取消正在跑的调用"),
    (154, "consequential-hint", "ToolAnnotations 新增 consequentialHint",
     "订票、转账、删数据这类高风险/不可逆操作标 true，代理会先让用户确认"),
    (155, "executetool-input-arguments", "executeTool() 的参数从 JSON 字符串改成对象",
     "直接传对象，不再 JSON.stringify；传不了 JSON 的对象会 reject"),
    (155, "inputschema-type", "getTools() 返回的 inputSchema 从字符串改成对象",
     "别再 JSON.parse(tool.inputSchema)，先判断 typeof"),
    (156, "ontoolactivated-ontoolcancel", "ontoolactivated / ontoolcancel 从 window 挪到 document.modelContext",
     "在 document.modelContext 上监听 toolactivated / toolcancel"),
    (156, "debugging-annotation", "ToolAnnotations 新增 debugging",
     "给开发调试用的工具标 true，通用代理会过滤掉"),
    (159, "output-schema", "registerTool 支持 outputSchema",
     "声明返回值的 JSON Schema；规范还没定输出不符时 executeTool 是否报错，调用方要自己校验"),
    (160, "tool-interface", "getTools() 返回 Tool 接口对象，window 成员改名 source",
     "读 tool.source ?? tool.window；空的 inputSchema/outputSchema/annotations 是 null 不是 undefined；"
     "JSON.stringify(tool) 得到 \"{}\"、{...tool} 什么都不拷、structuredClone(tool) 会抛错"),
    (160, "waitfortoolsuntil", "document.modelContext 新增 waitForToolsUntil(promise)",
     "单页应用换路由时告诉代理“工具还在注册”，最多等约 10 秒；旧版本没有，要写 ?.()"),
]

KNOWN_ANNOTATIONS = {
    "readOnlyHint": None,
    "untrustedContentHint": 149,
    "consequentialHint": 154,
    "debugging": 156,
}

RISKY_WORDS = None  # 见下方 _fix_risky()
READ_NAME = re.compile(r"^(get|list|search|find|query|read|fetch|lookup|check|show|view|count|describe|"
                       r"inspect|preview|calc|calculate|estimate|compare)(?=[A-Z_\-]|$)")
READ_DESC = re.compile(r"(查询|获取|查看|搜索|列出|统计|计算|^returns?\b|^gets?\b|^lists?\b|^searches\b|^looks? up\b)", re.I)
DEBUG_NAME = re.compile(r"(debug|internal|inspect|diagnos|devtools|dumpstate|getstate|调试|诊断)", re.I)
EXTERNAL_HINT = re.compile(r"(\bfetch\s*\(|XMLHttpRequest|\baxios\b|\.ajax\s*\(|WebSocket\s*\()")


def anchor(slug):
    return "%s#%s" % (DOC, slug)


# ---------------------------------------------------------------- 词法
class Tok(object):
    __slots__ = ("k", "v", "s", "e")

    def __init__(self, k, v, s, e):
        self.k, self.v, self.s, self.e = k, v, s, e

    def __repr__(self):
        return "Tok(%s,%r)" % (self.k, self.v)


REGEX_AFTER_KW = {"return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void",
                  "throw", "instanceof", "yield", "await"}
PUNCT3 = ("===", "!==", "...", "**=", "<<=", ">>=", "&&=", "||=", "??=")
PUNCT2 = ("?.", "=>", "==", "!=", "<=", ">=", "&&", "||", "??", "++", "--", "+=", "-=", "*=", "/=",
          "%=", "&=", "|=", "^=", "<<", ">>", "**")
ID_START = re.compile(r"[A-Za-z_$\u0080-\uffff]")
ID_RE = re.compile(r"[A-Za-z_$\u0080-\uffff][\w$\u0080-\uffff]*")
NUM_RE = re.compile(r"(?:0[xXoObB][0-9a-fA-F_]+|(?:\d[\d_]*\.?[\d_]*|\.\d[\d_]*)(?:[eE][+-]?\d+)?)n?")


def _skip_string(src, i):
    q = src[i]
    j = i + 1
    n = len(src)
    while j < n:
        c = src[j]
        if c == "\\":
            j += 2
            continue
        if c == q:
            return j + 1
        if c == "\n":
            return j  # 未闭合，到行尾为止（JSX 里的撇号之类）
        j += 1
    return n


def _skip_code_braces(src, j, comments):
    """从 ${ 之后开始，返回匹配 } 之后的位置。"""
    n = len(src)
    depth = 1
    while j < n:
        c = src[j]
        if c in "\"'":
            j = _skip_string(src, j)
            continue
        if c == "`":
            j = _skip_template(src, j, comments)
            continue
        if src.startswith("//", j):
            e = src.find("\n", j)
            e = n if e < 0 else e
            comments.append((j, e))
            j = e
            continue
        if src.startswith("/*", j):
            e = src.find("*/", j + 2)
            e = n if e < 0 else e + 2
            comments.append((j, e))
            j = e
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    return n


def _skip_template(src, i, comments):
    n = len(src)
    j = i + 1
    while j < n:
        c = src[j]
        if c == "\\":
            j += 2
            continue
        if c == "`":
            return j + 1
        if c == "$" and src.startswith("{", j + 1):
            j = _skip_code_braces(src, j + 2, comments)
            continue
        j += 1
    return n


def lex(src):
    """返回 (tokens, comments)。只求够用：字符串、模板、正则、注释都正确跳过。"""
    toks = []
    comments = []
    n = len(src)
    i = 0
    prev = None
    while i < n:
        c = src[i]
        if c in " \t\r\n\f\v\ufeff\u00a0\u2028\u2029":
            i += 1
            continue
        if c == "/" and src.startswith("//", i):
            e = src.find("\n", i)
            e = n if e < 0 else e
            comments.append((i, e))
            i = e
            continue
        if c == "/" and src.startswith("/*", i):
            e = src.find("*/", i + 2)
            e = n if e < 0 else e + 2
            comments.append((i, e))
            i = e
            continue
        if c in "\"'":
            e = _skip_string(src, i)
            t = Tok("str", src[i:e], i, e)
        elif c == "`":
            e = _skip_template(src, i, comments)
            t = Tok("tpl", src[i:e], i, e)
        elif c == "/" and _regex_allowed(prev):
            e = _scan_regex(src, i)
            if e is None:
                t = Tok("p", "/", i, i + 1)
            else:
                t = Tok("re", src[i:e], i, e)
        elif ID_START.match(c):
            m = ID_RE.match(src, i)
            t = Tok("id", m.group(0), i, m.end())
        elif c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit()):
            m = NUM_RE.match(src, i)
            e = m.end() if m and m.end() > i else i + 1
            t = Tok("num", src[i:e], i, e)
        else:
            v = None
            for p in PUNCT3:
                if src.startswith(p, i):
                    v = p
                    break
            if v is None:
                for p in PUNCT2:
                    if src.startswith(p, i):
                        # a?.5 是三元不是可选链
                        if p == "?." and i + 2 < n and src[i + 2].isdigit():
                            continue
                        v = p
                        break
            if v is None:
                v = c
            t = Tok("p", v, i, i + len(v))
        toks.append(t)
        prev = t
        i = t.e
    toks.append(Tok("eof", "", n, n))
    return toks, comments


def _regex_allowed(prev):
    if prev is None:
        return True
    if prev.k in ("num", "str", "tpl", "re"):
        return False
    if prev.k == "id":
        return prev.v in REGEX_AFTER_KW
    return prev.v not in (")", "]", "}")


def _scan_regex(src, i):
    n = len(src)
    j = i + 1
    in_class = False
    while j < n:
        c = src[j]
        if c == "\\":
            j += 2
            continue
        if c == "\n":
            return None
        if in_class:
            if c == "]":
                in_class = False
        elif c == "[":
            in_class = True
        elif c == "/":
            j += 1
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            return j
        j += 1
    return None


# ---------------------------------------------------------------- 对象字面量解析
class ParseError(Exception):
    pass


class Obj(object):
    def __init__(self, start, end=None):
        self.items = {}
        self.pos = {}
        self.spread = False
        self.start = start
        self.end = end


class Raw(object):
    """解析不了的表达式、函数、方法，保留原文。"""

    def __init__(self, text, start, kind="expr"):
        self.text = text
        self.start = start
        self.kind = kind

    def __repr__(self):
        return "Raw(%s,%r)" % (self.kind, self.text[:30])


OPENERS = {"(": ")", "[": "]", "{": "}"}
CLOSERS = {")", "]", "}"}
STOP = {",", ")", "]", "}", ";", "eof"}
_NOTHING = object()


def skip_balanced(toks, k):
    op = toks[k].v
    cl = OPENERS[op]
    depth = 0
    while toks[k].k != "eof":
        v = toks[k].v if toks[k].k == "p" else None
        if v in OPENERS:
            depth += 1
        elif v in CLOSERS:
            depth -= 1
            if depth == 0:
                return k + 1
        k += 1
    raise ParseError("unbalanced %s" % op)


def skip_expr(toks, k):
    while True:
        t = toks[k]
        if t.k == "eof":
            return k
        if t.k == "p":
            if t.v in OPENERS:
                k = skip_balanced(toks, k)
                continue
            if t.v in (",", ";") or t.v in CLOSERS:
                return k
        k += 1


def unquote(s):
    body = s[1:-1] if len(s) >= 2 and s[-1] == s[0] else s[1:]
    out = []
    i = 0
    esc = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "b": "\b", "f": "\f", "v": "\v"}
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            d = body[i + 1]
            if d == "u" and re.match(r"[0-9a-fA-F]{4}", body[i + 2:i + 6]):
                out.append(chr(int(body[i + 2:i + 6], 16)))
                i += 6
                continue
            out.append(esc.get(d, d))
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _is_stop(t):
    return t.k == "eof" or (t.k == "p" and t.v in STOP)


def parse_value(toks, k, src):
    t = toks[k]
    start = t.s
    v = _NOTHING
    k2 = k
    try:
        if t.k == "p" and t.v == "{":
            v, k2 = parse_object(toks, k, src)
        elif t.k == "p" and t.v == "[":
            v, k2 = parse_array(toks, k, src)
        elif t.k == "str":
            v, k2 = unquote(t.v), k + 1
        elif t.k == "tpl" and "${" not in t.v:
            v, k2 = t.v[1:-1], k + 1
        elif t.k == "num":
            try:
                v = float(t.v.replace("_", "")) if "." in t.v or "e" in t.v.lower() else int(t.v.replace("_", ""), 0)
            except ValueError:
                v = Raw(t.v, start)
            k2 = k + 1
        elif t.k == "p" and t.v == "-" and toks[k + 1].k == "num":
            inner, k2 = parse_value(toks, k + 1, src)
            v = -inner if isinstance(inner, (int, float)) else _NOTHING
        elif t.k == "id" and t.v in ("true", "false", "null", "undefined"):
            v = {"true": True, "false": False, "null": None, "undefined": Raw("undefined", start)}[t.v]
            k2 = k + 1
    except ParseError:
        v = _NOTHING
    if v is not _NOTHING and _is_stop(toks[k2]):
        return v, k2
    k2 = skip_expr(toks, k)
    end = toks[k2 - 1].e if k2 > k else t.e
    kind = "func" if _looks_function(toks, k) else "expr"
    if k2 == k:
        raise ParseError("empty value")
    return Raw(src[start:end], start, kind), k2


def _looks_function(toks, k):
    t = toks[k]
    if t.k == "id" and t.v in ("function", "async"):
        return True
    if t.k == "p" and t.v == "(":
        try:
            j = skip_balanced(toks, k)
        except ParseError:
            return False
        return toks[j].v == "=>" or toks[j].v == ":"
    return t.k == "id" and toks[k + 1].v == "=>"


def parse_array(toks, k, src):
    if toks[k].v != "[":
        raise ParseError("not array")
    k += 1
    out = []
    while True:
        t = toks[k]
        if t.k == "eof":
            raise ParseError("eof in array")
        if t.k == "p" and t.v == "]":
            return out, k + 1
        if t.k == "p" and t.v == ",":
            k += 1
            continue
        if t.k == "p" and t.v == "...":
            k = skip_expr(toks, k + 1)
            out.append(Raw("...", t.s))
            continue
        v, k = parse_value(toks, k, src)
        out.append(v)
        if toks[k].v not in (",", "]"):
            raise ParseError("bad array")


MODIFIERS = {"async", "get", "set", "static"}


def parse_object(toks, k, src):
    if toks[k].v != "{":
        raise ParseError("not object")
    obj = Obj(toks[k].s)
    k += 1
    while True:
        t = toks[k]
        if t.k == "eof":
            raise ParseError("eof in object")
        if t.k == "p" and t.v == "}":
            obj.end = t.e
            return obj, k + 1
        if t.k == "p" and t.v == "...":
            k = skip_expr(toks, k + 1)
            obj.spread = True
        else:
            while (toks[k].k == "id" and toks[k].v in MODIFIERS and
                   (toks[k + 1].k in ("id", "str", "num") or toks[k + 1].v in ("[", "*"))):
                k += 1
            if toks[k].v == "*":
                k += 1
            kt = toks[k]
            if kt.k in ("id", "num"):
                key = kt.v
                k += 1
            elif kt.k == "str":
                key = unquote(kt.v)
                k += 1
            elif kt.k == "p" and kt.v == "[":
                k = skip_balanced(toks, k)
                key = None
            else:
                raise ParseError("bad key %r" % kt.v)
            nt = toks[k]
            if nt.v == ":" and nt.k == "p":
                val, k = parse_value(toks, k + 1, src)
            elif nt.v == "(" and nt.k == "p":
                ms = t.s
                k = skip_balanced(toks, k)
                guard = 0
                while toks[k].v != "{" and toks[k].k != "eof" and guard < 200:
                    k += 1
                    guard += 1
                if toks[k].v != "{":
                    raise ParseError("method body")
                k = skip_balanced(toks, k)
                val = Raw(src[ms:toks[k - 1].e], ms, "method")
            elif nt.k == "p" and nt.v in (",", "}"):
                val = Raw(key or "", kt.s, "ref")
            elif nt.k == "p" and nt.v == "=":  # 解构默认值，不是对象字面量
                raise ParseError("pattern")
            else:
                raise ParseError("bad after key %r" % nt.v)
            if key is not None:
                obj.items[key] = val
                obj.pos[key] = kt.s
        t = toks[k]
        if t.k == "p" and t.v == ",":
            k += 1
        elif t.k == "p" and t.v == "}":
            continue
        else:
            raise ParseError("expected , or }")


# ---------------------------------------------------------------- 文件视图
class Source(object):
    def __init__(self, path, text):
        self.path = path
        self.text = text
        ext = os.path.splitext(path)[1].lower()
        self.is_html = ext in HTML_EXT
        self.line_starts = [0] + [m.end() for m in re.finditer(r"\n", text)]
        if self.is_html:
            js_view = self._html_js_view(text)
        else:
            js_view = text
        self.js = js_view
        self.toks, comments = lex(js_view)
        code = list(text)
        for s, e in comments:
            for i in range(s, min(e, len(code))):
                if code[i] != "\n":
                    code[i] = " "
        if self.is_html:
            spans = [(m.start(), m.end()) for m in re.finditer(r"<!--.*?-->", text, re.S)]
            spans += self._html_data_blocks(text)
            for s, e in spans:
                for i in range(s, e):
                    if code[i] != "\n":
                        code[i] = " "
        self.code = "".join(code)
        self.lines = text.split("\n")
        self.ignore_all = "webmcp-lint-disable-file" in text

    @staticmethod
    def _script_blocks(text):
        """返回 [(内容起, 内容止, 是不是 JS)]。"""
        out = []
        for m in re.finditer(r"<script\b([^>]*)>(.*?)</script\s*>", text, re.S | re.I):
            attrs = m.group(1).lower()
            tm = re.search(r"type\s*=\s*['\"]?([^'\"\s>]+)", attrs)
            is_js = not (tm and ("json" in tm.group(1) or "template" in tm.group(1) or "importmap" in tm.group(1)))
            out.append((m.start(2), m.end(2), is_js))
        return out

    @classmethod
    def _html_data_blocks(cls, text):
        return [(s, e) for s, e, js in cls._script_blocks(text) if not js]

    @classmethod
    def _html_js_view(cls, text):
        buf = [c if c == "\n" else " " for c in text]
        for s, e, is_js in cls._script_blocks(text):
            if is_js:
                buf[s:e] = list(text[s:e])
        return "".join(buf)

    def line_of(self, off):
        return bisect.bisect_right(self.line_starts, off)

    def line_text(self, line):
        if 1 <= line <= len(self.lines):
            return self.lines[line - 1].rstrip("\r")
        return ""

    def ignored(self, line):
        if self.ignore_all:
            return True
        if "webmcp-lint-disable-line" in self.line_text(line):
            return True
        return "webmcp-lint-disable-next-line" in self.line_text(line - 1)


class Finding(object):
    def __init__(self, path, line, sev, rule, msg, fix="", version=None, slug=None, snippet=""):
        self.path, self.line, self.sev, self.rule = path, line, sev, rule
        self.msg, self.fix, self.version, self.slug, self.snippet = msg, fix, version, slug, snippet

    def as_dict(self):
        d = {"file": self.path, "line": self.line, "severity": self.sev, "rule": self.rule,
             "message": self.msg, "fix": self.fix}
        if self.version:
            d["chrome"] = self.version
        if self.slug:
            d["doc"] = anchor(self.slug)
        if self.snippet:
            d["code"] = self.snippet
        return d


# ---------------------------------------------------------------- 规则
def sev_by_version(chrome, version, before="warn", after="error"):
    return after if chrome >= version else before


class Linter(object):
    def __init__(self, chrome=DEFAULT_CHROME):
        self.chrome = chrome
        self.findings = []
        self.tools = []  # (path, line, name)
        self.files = 0
        self.webmcp_files = 0
        self._pending_defs = []

    # -- 工具函数
    def add(self, src, off, sev, rule, msg, fix="", version=None, slug=None):
        line = src.line_of(off)
        if src.ignored(line):
            return
        snip = src.line_text(line).strip()
        if len(snip) > 160:
            snip = snip[:157] + "..."
        self.findings.append(Finding(src.path, line, sev, rule, msg, fix, version, slug, snip))

    def lint_text(self, path, text):
        self.files += 1
        src = Source(path.replace("\\", "/"), text)
        if not re.search(r"modelContext|registerTool|toolparamtitle|ontoolactivated|ontoolcancel|"
                         r"toolactivated|toolcancel|getTools|executeTool|waitForToolsUntil", src.code):
            return src
        self.webmcp_files += 1
        self.rule_patterns(src)
        self.rule_register_calls(src)
        self.rule_tool_defs(src)
        return src

    # -- 正则类规则（API 改名、删除）
    def rule_patterns(self, src):
        code = src.code
        c = self.chrome

        def line_has(off, pat):
            ln = src.line_of(off)
            s = src.line_starts[ln - 1]
            e = src.line_starts[ln] if ln < len(src.line_starts) else len(code)
            return re.search(pat, code[s:e]) is not None

        # WM101 navigator.modelContext
        for m in re.finditer(r"\bnavigator\s*(?:\?\.|\.)\s*modelContext\b|['\"]modelContext['\"]\s+in\s+navigator\b", code):
            if line_has(m.start(), r"\bdocument\s*(?:\?\.|\.)\s*modelContext\b|['\"]modelContext['\"]\s+in\s+document"):
                if c >= 152:
                    self.add(src, m.start(), "info", "WM101",
                             "navigator.modelContext 兼容兜底：Chrome 152 已删除，这半句只对 149～151 起作用",
                             "不再支持 Chrome 151 及以下时删掉 `|| navigator.modelContext`",
                             152, "navigator-modelcontext-removed")
                continue
            self.add(src, m.start(), sev_by_version(c, 152), "WM101",
                     "navigator.modelContext 在 Chrome 150 弃用、152 删除，Chrome 152 起拿到的是 undefined",
                     "改成 document.modelContext；要兼容 150 以前写 `const mc = document.modelContext || navigator.modelContext`",
                     152, "navigator-modelcontext-removed")

        # WM102 provideContext / clearContext
        for m in re.finditer(r"(?:\.|\?\.)\s*(provideContext|clearContext)\s*(?:\?\.\s*)?\(", code):
            self.add(src, m.start(), sev_by_version(c, 147), "WM102",
                     "%s() 在 Chrome 147 已删除" % m.group(1),
                     "改用 registerTool() 逐个注册；要撤掉某个工具用注册时传入的 AbortSignal",
                     147, "providecontext-clearcontext-removed")

        # WM103 unregisterTool
        for m in re.finditer(r"(?:\.|\?\.)\s*unregisterTool\s*(\?\.)?\s*\(", code):
            if m.group(1):
                if c >= 148:
                    self.add(src, m.start(), "info", "WM103",
                             "unregisterTool?.() 兼容兜底：Chrome 148 起这个方法不存在，这句只对 147 及以下起作用",
                             "确认已在 registerTool 传了 { signal } 并调用 controller.abort()；不再支持 147 时删掉",
                             148, "unregister-tool-signal")
                continue
            self.add(src, m.start(), sev_by_version(c, 148), "WM103",
                     "unregisterTool() 在 Chrome 148 已删除，调用会抛 TypeError",
                     "registerTool(tool, { signal: controller.signal })，要注销时 controller.abort()",
                     148, "unregister-tool-signal")

        # WM104 toolparamtitle
        for m in re.finditer(r"\btoolparamtitle\b", code, re.I):
            self.add(src, m.start(), "warn", "WM104",
                     "HTML 属性 toolparamtitle 在 Chrome 148 已删除，不再进入生成的 JSON Schema",
                     "删掉这个属性；参数说明写在别处（官方说以后可能用 `<label>`，目前未定）",
                     148, "toolparamtitle-removed")

        # WM106 window 上的 toolactivated / toolcancel
        compat_evt = re.search(r"in\s*\(?\s*document\s*\.\s*modelContext", code) is not None
        pats = [
            r"\bwindow\s*\.\s*on(toolactivated|toolcancel)\b",
            r"\bwindow\s*\.\s*(?:add|remove)EventListener\s*\(\s*['\"`](toolactivated|toolcancel)['\"`]",
            r"(?<![.\w$])(?:add|remove)EventListener\s*\(\s*['\"`](toolactivated|toolcancel)['\"`]",
            r"(?<![.\w$])on(toolactivated|toolcancel)\s*=(?!=)",
        ]
        seen = set()
        for p in pats:
            for m in re.finditer(p, code):
                if m.start() in seen:
                    continue
                seen.add(m.start())
                if compat_evt:
                    self.add(src, m.start(), "info", "WM106",
                             "toolactivated/toolcancel 已有兼容判断（`in document.modelContext`），window 分支只对 155 及以下起作用",
                             "不再支持 Chrome 155 时只留 document.modelContext 分支",
                             156, "ontoolactivated-ontoolcancel")
                    continue
                self.add(src, m.start(), sev_by_version(c, 156), "WM106",
                         "%s 事件从 Chrome 156 起挪到 document.modelContext，挂在 window 上收不到" % m.group(1),
                         "document.modelContext.addEventListener('%s', ...)；要兼容旧版本照官方示例先判断 "
                         "`'on%s' in document.modelContext`" % (m.group(1), m.group(1)),
                         156, "ontoolactivated-ontoolcancel")

        # WM107 executeTool 传 JSON 字符串
        for m in re.finditer(r"\.\s*executeTool\s*\(", code):
            k = self._tok_at(src, m.end() - 1)
            if k is None:
                continue
            try:
                end = skip_balanced(src.toks, k)
            except ParseError:
                continue
            args = code[src.toks[k].s:src.toks[end - 1].e]
            if re.search(r"JSON\s*\.\s*stringify", args):
                around = code[max(0, m.start() - 600):m.start()]
                if "Failed to parse input" in around:
                    self.add(src, m.start(), "info", "WM107",
                             "executeTool 字符串参数兼容兜底（catch \"Failed to parse input\"）",
                             "旧版稳定版都到 155 以上后删掉兜底", 155, "executetool-input-arguments")
                    continue
                self.add(src, m.start(), sev_by_version(c, 155, "info", "warn"), "WM107",
                         "executeTool() 从 Chrome 155 起直接收对象，JSON.stringify 后的字符串只是暂时兼容",
                         "直接传对象：executeTool(tool, { answer: 42 })；要兼容旧版本照官方示例 catch \"Failed to parse input\" 再传字符串",
                         155, "executetool-input-arguments")

        # WM108 JSON.parse(tool.inputSchema)
        for m in re.finditer(r"JSON\s*\.\s*parse\s*\(\s*[\w$.?\[\]'\"]*\.\s*inputSchema\b", code):
            if line_has(m.start(), r"typeof\s+[\w$.?]*inputSchema\s*={2,3}\s*['\"]string"):
                if c >= 155:
                    self.add(src, m.start(), "info", "WM108",
                             "inputSchema 字符串兼容兜底：Chrome 155 起 getTools() 返回的就是对象",
                             "不再支持 154 及以下时去掉 typeof 判断", 155, "inputschema-type")
                continue
            self.add(src, m.start(), sev_by_version(c, 155), "WM108",
                     "Chrome 155 起 getTools() 返回的 inputSchema 是对象，JSON.parse(对象) 会抛 SyntaxError",
                     "`typeof tool.inputSchema === 'string' ? JSON.parse(tool.inputSchema) : tool.inputSchema`",
                     155, "inputschema-type")

        # WM109 tool.window
        for m in re.finditer(r"\b[\w$]*[Tt]ool[\w$]*\s*(?:\?\.|\.)\s*window\b", code):
            if line_has(m.start(), r"\.\s*source\b"):
                if c >= 160:
                    self.add(src, m.start(), "info", "WM109",
                             "tool.window 兼容兜底：Chrome 160 起叫 tool.source", "不再支持 159 时删掉",
                             160, "tool-interface")
                continue
            self.add(src, m.start(), sev_by_version(c, 160), "WM109",
                     "getTools() 返回对象的 window 成员从 Chrome 160（2027-01-05 进稳定版）起改名 source",
                     "`const source = tool.source ?? tool.window`", 160, "tool-interface")

        # WM110 序列化 Tool 对象
        if re.search(r"\bgetTools\s*\(", code):
            for m in re.finditer(r"JSON\s*\.\s*stringify\s*\(\s*([\w$]*[Tt]ools?[\w$]*)\s*[,)]|"
                                 r"\{\s*\.\.\.\s*([\w$]*[Tt]ool[\w$]*)\s*[},]|"
                                 r"structuredClone\s*\(\s*([\w$]*[Tt]ool[\w$]*)\s*\)", code):
                what = m.group(0).strip()
                self.add(src, m.start(), sev_by_version(c, 160), "WM110",
                         "Chrome 160 起 getTools() 返回 Tool 接口对象：JSON.stringify 得到 \"{}\"、展开 {...tool} 什么都不拷、"
                         "structuredClone 会抛错（这里：%s）" % what[:40],
                         "逐个读需要的字段：name、title、description、origin、inputSchema、outputSchema、annotations、source",
                         160, "tool-interface")

        # WM111 === undefined
        for m in re.finditer(r"\.\s*(inputSchema|outputSchema|annotations)\s*(===|!==)\s*undefined\b|"
                             r"typeof\s+[\w$.?]*\.(inputSchema|outputSchema|annotations)\s*(===|!==)\s*['\"]undefined['\"]|"
                             r"\bundefined\s*(===|!==)\s*[\w$.?]*\.(inputSchema|outputSchema|annotations)\b", code):
            field = m.group(1) or m.group(3) or m.group(6)
            self.add(src, m.start(), sev_by_version(c, 160), "WM111",
                     "Chrome 160 起没填的 %s 是 null 不是 undefined，严格比较 undefined 会判错" % field,
                     "改成 `tool.%s == null`（两个等号，同时匹配 null 和 undefined）或 `?? null`" % field,
                     160, "tool-interface")

        # WM112 waitForToolsUntil 没写 ?.
        for m in re.finditer(r"(\?\.|\.)\s*waitForToolsUntil\s*(\?\.)?\s*\(", code):
            if m.group(2) or c >= 160:
                continue
            self.add(src, m.start(), "warn", "WM112",
                     "waitForToolsUntil() 从 Chrome 160 才有，旧版本直接调用会抛 TypeError",
                     "照官方示例写 `document.modelContext.waitForToolsUntil?.(promise)`",
                     160, "waitfortoolsuntil")

    def _tok_at(self, src, off):
        toks = src.toks
        lo, hi = 0, len(toks) - 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if toks[mid].s < off:
                lo = mid + 1
            elif toks[mid].s > off:
                hi = mid - 1
            else:
                return mid
        return None

    # -- registerTool 调用：有没有处理返回的 Promise
    def rule_register_calls(self, src):
        toks = src.toks
        for k, t in enumerate(toks):
            if not (t.k == "id" and t.v == "registerTool" and k > 0 and toks[k - 1].v in (".", "?.")):
                continue
            j = k + 1
            if toks[j].v == "?.":
                j += 1
            if toks[j].v == "<":  # TS 泛型
                depth = 0
                while toks[j].k != "eof":
                    if toks[j].v == "<":
                        depth += 1
                    elif toks[j].v == ">":
                        depth -= 1
                        if depth == 0:
                            j += 1
                            break
                    j += 1
            if toks[j].v != "(":
                continue
            try:
                close = skip_balanced(toks, j)
            except ParseError:
                continue
            # 第一个参数是字面量就做工具检查
            if toks[j + 1].v == "{":
                try:
                    obj, _ = parse_object(toks, j + 1, src.js)
                    obj._from_register = True
                    self._pending_defs.append(obj)
                except ParseError:
                    pass
            # 往回找表达式链的开头
            b = k - 1
            while b > 0:
                if toks[b].v in (".", "?."):
                    b -= 1
                    if toks[b].v in (")", "]"):
                        b = self._back_balanced(toks, b)
                        if b is None:
                            break
                        b -= 1
                        if toks[b].k == "id":
                            continue
                        b += 1
                        break
                    if toks[b].k == "id":
                        b -= 1
                        continue
                    break
                break
            before = toks[b] if b >= 0 else None
            after = toks[close]
            handled = False
            if before is not None and before.k == "id" and before.v in ("await", "return", "yield"):
                handled = True
            elif before is not None and before.k == "p" and before.v in ("=", "=>", "(", ",", "[", ":", "?",
                                                                       "||", "&&", "??", "!", "+"):
                handled = True
            if after.v in (".", "?.") and toks[close + 1].v in ("then", "catch", "finally"):
                handled = True
            if not handled and self.chrome >= 151:
                self.add(src, t.s, "warn", "WM105",
                         "registerTool() 从 Chrome 151 起返回 Promise，这里没 await 也没 .catch，注册失败会变成未处理的 rejection",
                         "`try { await document.modelContext.registerTool(tool) } catch (e) { ... }`；"
                         "批量注册用 Promise.allSettled",
                         151, "registertool-promise")

    @staticmethod
    def _back_balanced(toks, b):
        cl = toks[b].v
        op = {")": "(", "]": "["}[cl]
        depth = 0
        while b >= 0:
            v = toks[b].v if toks[b].k == "p" else None
            if v in (")", "]", "}"):
                depth += 1
            elif v in ("(", "[", "{"):
                depth -= 1
                if depth == 0:
                    return b if v == op else None
            b -= 1
        return None

    # -- 工具定义体检
    def rule_tool_defs(self, src):
        toks = src.toks
        defs = {}
        for obj in self._pending_defs:
            defs[obj.start] = obj
        self._pending_defs = []
        for k, t in enumerate(toks):
            if not (t.k == "id" and t.v == "execute" and toks[k + 1].v in (":", "(") and
                    toks[k - 1].v in ("{", ",", "async")):
                continue
            # 找外层 {
            b = k - 1
            depth = 0
            found = None
            while b >= 0:
                v = toks[b].v if toks[b].k == "p" else None
                if v in CLOSERS:
                    depth += 1
                elif v in OPENERS:
                    if depth == 0:
                        if v == "{":
                            found = b
                        break
                    depth -= 1
                b -= 1
            if found is None or toks[found].s in defs:
                continue
            try:
                obj, _ = parse_object(toks, found, src.js)
            except ParseError:
                continue
            if "name" in obj.items:
                defs[obj.start] = obj
        for start in sorted(defs):
            self.check_tool(src, defs[start])

    def check_tool(self, src, obj):
        it = obj.items
        c = self.chrome
        from_reg = getattr(obj, "_from_register", False)
        name = it.get("name")
        tname = name if isinstance(name, str) else "?"
        label = "工具 %s：" % tname
        if "name" not in it and not obj.spread:
            self.add(src, obj.start, "error", "WM201", "registerTool 的工具定义没有 name",
                     "加 name（官方示例都是 camelCase 或 snake_case 英文名）", None, None)
        elif isinstance(name, str) and not name.strip():
            self.add(src, obj.pos["name"], "error", "WM201", "工具 name 是空字符串", "填一个英文工具名")
        if isinstance(name, str) and name.strip():
            self.tools.append((src.path, src.line_of(obj.start), name))
        desc = it.get("description")
        if "description" not in it and not obj.spread:
            self.add(src, obj.start, "warn", "WM202", label + "没有 description，代理只能靠名字猜用途",
                     "写一句“做什么、什么时候用”的说明（官方示例每个工具都有）")
        elif isinstance(desc, str) and _text_weight(desc.strip()) < 10:
            self.add(src, obj.pos["description"], "info", "WM202",
                     label + "description 只有 %d 个字，代理不好判断什么时候该调用" % len(desc.strip()),
                     "写清做什么、需要什么参数、返回什么")
        ex = it.get("execute")
        if from_reg and ex is None and not obj.spread:
            self.add(src, obj.start, "error", "WM203", label + "registerTool 的工具定义没有 execute",
                     "加 execute(input, { signal }) { ... }")
        ex_text = ex.text if isinstance(ex, Raw) else ""

        # inputSchema
        schema = it.get("inputSchema")
        params = destructured_params(ex_text) if ex_text else None
        if "inputSchema" in it:
            self._check_schema(src, obj.pos["inputSchema"], schema, label, "inputSchema", params)
        elif params and not obj.spread:
            self.add(src, obj.pos.get("execute", obj.start), "warn", "WM206",
                     label + "execute 读了参数 %s，却没写 inputSchema，代理不知道该传什么" % ", ".join(params),
                     "补 inputSchema: { type: 'object', properties: {...}, required: [...] }")

        if "outputSchema" in it:
            if c < 159:
                self.add(src, obj.pos["outputSchema"], "info", "WM215",
                         label + "outputSchema 从 Chrome 159 起才支持", "", 159, "output-schema")
            self._check_schema(src, obj.pos["outputSchema"], it["outputSchema"], label, "outputSchema", None)

        # annotations
        ann = it.get("annotations")
        ann_items = ann.items if isinstance(ann, Obj) else {}
        if isinstance(ann, Obj):
            for key, val in ann_items.items():
                if key not in KNOWN_ANNOTATIONS:
                    close = difflib.get_close_matches(key, list(KNOWN_ANNOTATIONS), n=1, cutoff=0.75)
                    if close:
                        self.add(src, ann.pos[key], "warn", "WM208",
                                 label + "annotations 里的 %s 疑似拼错，应为 %s（拼错了浏览器不会认）" % (key, close[0]),
                                 "改成 %s" % close[0])
                    else:
                        self.add(src, ann.pos[key], "info", "WM208",
                                 label + "annotations 里的 %s 不在官方更新页列出的字段里" % key,
                                 "官方页列出的：readOnlyHint、untrustedContentHint、consequentialHint、debugging")
                    continue
                if not isinstance(val, bool) and not isinstance(val, Raw):
                    self.add(src, ann.pos[key], "warn", "WM208",
                             label + "annotations.%s 应该是 true/false，这里是 %r" % (key, val),
                             "改成布尔值")
                since = KNOWN_ANNOTATIONS[key]
                if since and c < since:
                    self.add(src, ann.pos[key], "info", "WM215",
                             label + "annotations.%s 从 Chrome %d 起才有" % (key, since), "", since,
                             {149: "untrusted-content-hint", 154: "consequential-hint", 156: "debugging-annotation"}[since])

        # 风险/只读/外部数据/调试 提示
        if isinstance(name, str):
            text_for_risk = name + " " + (desc if isinstance(desc, str) else "")
            pos = obj.pos.get("name", obj.start)
            risky = RISKY_WORDS.search(_split_camel(name)) or (isinstance(desc, str) and RISKY_WORDS.search(desc) and
                                                                not READ_DESC.search(desc))
            ro = ann_items.get("readOnlyHint")
            cq = ann_items.get("consequentialHint")
            looks_read = bool(READ_NAME.search(name)) or (isinstance(desc, str) and READ_DESC.search(desc.strip()))
            if risky and not looks_read and cq is not True and not isinstance(cq, Raw):
                w = RISKY_WORDS.search(_split_camel(name)) or RISKY_WORDS.search(text_for_risk)
                self.add(src, pos, "warn", "WM209",
                         label + "看起来是会改数据/花钱/发消息的操作（命中“%s”），没标 consequentialHint: true" % w.group(0),
                         "annotations: { readOnlyHint: false, consequentialHint: true }，代理执行前会先让用户确认",
                         154, "consequential-hint")
                if ro is True:
                    self.add(src, ann.pos["readOnlyHint"], "warn", "WM209",
                             label + "标了 readOnlyHint: true，但名字/说明像是写操作", "确认后改成 false")
            if looks_read and "readOnlyHint" not in ann_items and not risky:
                self.add(src, pos, "info", "WM210",
                         label + "看起来只读（查询/获取类），可以标 readOnlyHint: true", "annotations: { readOnlyHint: true }")
            if ex_text and EXTERNAL_HINT.search(ex_text) and "untrustedContentHint" not in ann_items:
                self.add(src, obj.pos.get("execute", pos), "info", "WM211",
                         label + "execute 里请求了网络，如果返回的是外部或未经核实的内容，应标 untrustedContentHint: true",
                         "annotations: { untrustedContentHint: true }", 149, "untrusted-content-hint")
            if DEBUG_NAME.search(name) and "debugging" not in ann_items:
                self.add(src, pos, "info", "WM212",
                         label + "名字像调试工具，标 debugging: true 后通用代理会过滤掉它",
                         "annotations: { readOnlyHint: true, debugging: true }", 156, "debugging-annotation")
        if ex_text and re.search(r"\bfetch\s*\(", ex_text) and not re.search(r"\bsignal\b", ex_text):
            self.add(src, obj.pos.get("execute", obj.start), "info", "WM213",
                     label + "execute 里调了 fetch 但没用 signal，用户/代理取消时请求还会跑完",
                     "execute: async (input, { signal }) => { await fetch(url, { signal }) }（Chrome 153 起固定传入）",
                     153, "execute-abort-signal")

    def _check_schema(self, src, pos, schema, label, field, params):
        if isinstance(schema, str):
            self.add(src, pos, "warn", "WM204",
                     label + "%s 写成了字符串；注册时要传 JSON Schema 对象" % field,
                     "去掉引号或 JSON.stringify，直接写对象", 155, "inputschema-type")
            return
        if isinstance(schema, Raw):
            if re.search(r"JSON\s*\.\s*stringify", schema.text):
                self.add(src, pos, "warn", "WM204",
                         label + "%s 被 JSON.stringify 成了字符串；注册时要传对象" % field,
                         "去掉 JSON.stringify", 155, "inputschema-type")
            return
        if schema is None:
            return
        if not isinstance(schema, Obj):
            self.add(src, pos, "warn", "WM205", label + "%s 应该是 JSON Schema 对象" % field, "")
            return
        it = schema.items
        typ = it.get("type")
        if field == "inputSchema" and isinstance(typ, str) and typ != "object":
            self.add(src, pos, "warn", "WM205",
                     label + "inputSchema 顶层 type 是 %r；工具参数是一个对象，官方示例顶层都是 \"object\"" % typ,
                     "type: 'object'，参数放进 properties")
        if field == "inputSchema" and "type" not in it and not schema.spread:
            self.add(src, pos, "info", "WM205", label + "inputSchema 没写顶层 type", "补 type: 'object'")
        props = it.get("properties")
        pnames = list(props.items) if isinstance(props, Obj) else None
        req = it.get("required")
        if req is not None and not isinstance(req, Raw):
            if not isinstance(req, list):
                self.add(src, schema.pos["required"], "warn", "WM205",
                         label + "%s.required 应该是字符串数组" % field, "required: ['a', 'b']")
            elif pnames is not None and not props.spread:
                for r in req:
                    if isinstance(r, str) and r not in pnames:
                        self.add(src, schema.pos["required"], "error", "WM205",
                                 label + "%s.required 里的 %r 在 properties 里没有定义" % (field, r),
                                 "补上这个属性的定义，或从 required 删掉")
        if isinstance(props, Obj):
            nodesc = [p for p, v in props.items.items() if isinstance(v, Obj) and "description" not in v.items]
            if field == "inputSchema" and nodesc and len(nodesc) == len(props.items) and len(nodesc) > 1:
                self.add(src, schema.pos["properties"], "info", "WM207",
                         label + "参数 %s 都没写 description" % ", ".join(nodesc),
                         "每个参数补一句 description，代理才知道填什么")
            for p, v in props.items.items():
                if isinstance(v, Obj):
                    pt = v.items.get("type")
                    if isinstance(pt, str) and pt not in ("string", "number", "integer", "boolean", "object",
                                                          "array", "null"):
                        self.add(src, v.start, "warn", "WM205",
                                 label + "参数 %s 的 type 是 %r，不是 JSON Schema 类型" % (p, pt),
                                 "用 string / number / integer / boolean / object / array / null")
            if params and not props.spread:
                missing = [p for p in params if p not in props.items]
                if missing:
                    self.add(src, pos, "warn", "WM206",
                             label + "execute 读了 %s，但 inputSchema.properties 里没有" % ", ".join(missing),
                             "在 properties 里补上这些参数")


def _text_weight(s):
    """中文一个字按两个英文字符算。"""
    return sum(2 if ord(ch) > 0x2e80 else 1 for ch in s)


def _split_camel(name):
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return s.replace("-", "_")


def destructured_params(text):
    m = re.match(r"\s*(?:async\s+)?(?:function\b\s*\*?\s*[\w$]*\s*)?(?:[\w$]+\s*)?\(\s*\{([^{}()]*)\}", text)
    if not m:
        return None
    out = []
    for part in m.group(1).split(","):
        part = part.strip()
        if not part or part.startswith("..."):
            continue
        part = part.split("=")[0].strip()
        if ":" in part:
            part = part.split(":")[0].strip()
        part = part.strip("'\"")
        if re.match(r"^[\w$]+$", part):
            out.append(part)
    return out or None


# ---------------------------------------------------------------- 风险词边界：只匹配完整单词片段
def _fix_risky():
    global RISKY_WORDS
    RISKY_WORDS = re.compile(
        r"(?:(?<=_)|(?<=\b)|^)(book|reserve|order|purchase|buy|checkout|pay|payment|transfer|refund|withdraw|"
        r"delete|remove|destroy|erase|drop|cancel|send|email|post|publish|submit|sign|approve|unsubscribe)"
        r"(?=_|\b|$|s\b|ed\b|ing\b)|(预订|预约|下单|购买|支付|付款|转账|退款|提现|删除|移除|注销|取消|发送|发布|提交|签署|审批|扣款)",
        re.I)


_fix_risky()


# ---------------------------------------------------------------- 建议改法（--diff）
def suggest_fixes(src, chrome):
    """只做两种机械替换：navigator.modelContext→document.modelContext（非兼容写法），
    window 上的 toolactivated/toolcancel→document.modelContext。返回新文本。"""
    out_lines = []
    for i, line in enumerate(src.text.split("\n"), 1):
        code_line = src.code.split("\n")[i - 1] if i - 1 < len(src.code.split("\n")) else line
        new = line
        if src.ignored(i):
            out_lines.append(line)
            continue
        if re.search(r"\bnavigator\s*(?:\?\.|\.)\s*modelContext\b", code_line) and \
                not re.search(r"\bdocument\s*(?:\?\.|\.)\s*modelContext\b", code_line):
            new = re.sub(r"\bnavigator(\s*(?:\?\.|\.)\s*modelContext)\b", r"document\1", new)
        if not re.search(r"in\s*\(?\s*document\s*\.\s*modelContext", src.code):
            new = re.sub(r"\bwindow\s*\.\s*on(toolactivated|toolcancel)\b", r"document.modelContext.on\1", new)
            new = re.sub(r"\bwindow(\s*\.\s*(?:add|remove)EventListener\s*\(\s*['\"`](?:toolactivated|toolcancel)['\"`])",
                         r"document.modelContext\1", new)
        out_lines.append(new)
    return "\n".join(out_lines)


# ---------------------------------------------------------------- 文件遍历与输出
def iter_files(paths, include_vendor=False):
    for p in paths:
        if os.path.isfile(p):
            yield p
            continue
        for root, dirs, files in os.walk(p):
            dirs[:] = sorted(d for d in dirs if include_vendor or d not in SKIP_DIRS)
            for f in sorted(files):
                ext = os.path.splitext(f)[1].lower()
                if ext in JS_EXT or ext in HTML_EXT:
                    yield os.path.join(root, f)


def read_text(path):
    with open(path, "rb") as fh:
        data = fh.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        return None
    for enc in ("utf-8-sig", "gb18030", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return None


def run_scan(paths, chrome=DEFAULT_CHROME, include_vendor=False):
    lin = Linter(chrome)
    skipped = []
    sources = {}
    for f in iter_files(paths, include_vendor):
        text = read_text(f)
        if text is None:
            skipped.append(f)
            continue
        sources[f] = lin.lint_text(f, text)
    # 跨文件同名工具
    by_name = {}
    for path, line, name in lin.tools:
        by_name.setdefault(name, []).append((path, line))
    for name, locs in sorted(by_name.items()):
        if len(locs) > 1:
            where = "、".join("%s:%d" % (os.path.basename(p), l) for p, l in locs[1:4])
            p, l = locs[0]
            lin.findings.append(Finding(p, l, "info", "WM214",
                                        "工具名 %s 定义了 %d 次（另见 %s）；同一页面同时注册会让代理分不清" % (name, len(locs), where),
                                        "确认是按路由切换注册的；同时存在时改成不同的名字"))
    lin.findings.sort(key=lambda x: (x.path, x.line, -SEV_ORDER[x.sev], x.rule))
    return lin, skipped, sources


def summary(lin):
    cnt = {"error": 0, "warn": 0, "info": 0}
    for f in lin.findings:
        cnt[f.sev] += 1
    return cnt


def exit_code(lin):
    cnt = summary(lin)
    if cnt["error"]:
        return 2
    if cnt["warn"]:
        return 1
    return 0


def render_text(lin, skipped, show_info=True):
    out = []
    cnt = summary(lin)
    cur = None
    for f in lin.findings:
        if f.sev == "info" and not show_info:
            continue
        if f.path != cur:
            cur = f.path
            out.append("")
            out.append(f.path)
        ver = " [Chrome %d]" % f.version if f.version else ""
        out.append("  %d行 %s %s%s %s" % (f.line, SEV_CN[f.sev], f.rule, ver, f.msg))
        if f.snippet:
            out.append("      | %s" % f.snippet)
        if f.fix:
            out.append("      改法：%s" % f.fix)
    out.append("")
    out.append("扫了 %d 个文件，%d 个用到 WebMCP，识别出 %d 个工具定义；按 Chrome %d 判断。" %
               (lin.files, lin.webmcp_files, len(lin.tools), lin.chrome))
    out.append("严重 %d  注意 %d  提示 %d%s" % (cnt["error"], cnt["warn"], cnt["info"],
                                         "" if show_info else "（提示已隐藏）"))
    if skipped:
        out.append("没读的文件（超过 2MB 或编码无法识别）：%d 个" % len(skipped))
    out.append("依据：%s （%s 核对）" % (DOC, CHECKED))
    return "\n".join(out).lstrip("\n")


def render_md(lin, skipped):
    cnt = summary(lin)
    out = ["# WebMCP 体检报告", "",
           "- 按 Chrome %d 判断；扫了 %d 个文件，%d 个用到 WebMCP，识别出 %d 个工具定义" %
           (lin.chrome, lin.files, lin.webmcp_files, len(lin.tools)),
           "- 严重 %d，注意 %d，提示 %d" % (cnt["error"], cnt["warn"], cnt["info"]),
           "- 依据：[Chrome WebMCP API updates](%s)（%s 核对）" % (DOC, CHECKED), "",
           "| 文件:行 | 级别 | 规则 | 问题 | 改法 |", "|---|---|---|---|---|"]
    for f in lin.findings:
        rule = "[%s](%s)" % (f.rule, anchor(f.slug)) if f.slug else f.rule
        cell = lambda s: s.replace("|", "\\|").replace("\n", " ")
        out.append("| %s:%d | %s | %s | %s | %s |" % (cell(f.path), f.line, SEV_CN[f.sev], rule, cell(f.msg),
                                                    cell(f.fix)))
    if skipped:
        out += ["", "没读的文件：%d 个" % len(skipped)]
    return "\n".join(out) + "\n"


def render_table(fmt="text"):
    if fmt == "md":
        out = ["| Chrome | 改动 | 怎么改 |", "|---|---|---|"]
        for v, slug, what, how in TIMELINE:
            out.append("| [%d](%s) | %s | %s |" % (v, anchor(slug), what, how.replace("|", "\\|")))
        return "\n".join(out) + "\n"
    out = ["WebMCP 按 Chrome 版本的改动（依据 %s，%s 核对）" % (DOC, CHECKED), ""]
    for v, slug, what, how in TIMELINE:
        out.append("Chrome %d  %s" % (v, what))
        out.append("           %s" % how)
    out.append("")
    out.append("Chrome 160 预计 2027-01-05 进稳定版（官方页代码注释原话）。")
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="webmcp_lint.py",
                                 description="扫过时的 WebMCP 写法、体检 registerTool 工具定义（依据 Chrome 官方 WebMCP API updates）")
    ap.add_argument("--version", action="version", version="webmcp-lint " + __version__)
    sub = ap.add_subparsers(dest="cmd")
    sp = sub.add_parser("scan", help="扫描文件或目录")
    sp.add_argument("paths", nargs="+")
    sp.add_argument("--chrome", type=int, default=DEFAULT_CHROME,
                    help="按哪个 Chrome 版本判断（默认 %d，2026-12 稳定版）" % DEFAULT_CHROME)
    sp.add_argument("--json", action="store_true", help="输出 JSON")
    sp.add_argument("--md", metavar="FILE", help="另存 Markdown 报告")
    sp.add_argument("--no-info", action="store_true", help="不显示“提示”级别")
    sp.add_argument("--diff", action="store_true", help="打印机械替换的建议改法（不改文件）")
    sp.add_argument("--include-vendor", action="store_true", help="也扫 node_modules 等目录")
    tp = sub.add_parser("table", help="打印按 Chrome 版本的改动对照表")
    tp.add_argument("--md", action="store_true")
    args = ap.parse_args(argv)

    if args.cmd == "table":
        print(render_table("md" if args.md else "text"))
        return 0
    if args.cmd != "scan":
        ap.print_help()
        return 0
    for p in args.paths:
        if not os.path.exists(p):
            sys.stderr.write("找不到：%s\n" % p)
            return 3
    try:
        lin, skipped, sources = run_scan(args.paths, args.chrome, args.include_vendor)
    except Exception as e:  # pragma: no cover
        sys.stderr.write("webmcp-lint 出错：%s\n" % e)
        return 3
    if args.json:
        print(json.dumps({"tool": "webmcp-lint", "version": __version__, "chrome": lin.chrome,
                          "doc": DOC, "files": lin.files, "webmcp_files": lin.webmcp_files,
                          "tools": len(lin.tools), "summary": summary(lin),
                          "findings": [f.as_dict() for f in lin.findings]}, ensure_ascii=False, indent=1))
    else:
        print(render_text(lin, skipped, not args.no_info))
    if args.md:
        with open(args.md, "w", encoding="utf-8") as fh:
            fh.write(render_md(lin, skipped))
    if args.diff:
        for path, src in sources.items():
            if src is None:
                continue
            new = suggest_fixes(src, lin.chrome)
            if new != src.text:
                d = difflib.unified_diff(src.text.splitlines(True), new.splitlines(True),
                                         path, path + "（建议）")
                sys.stdout.write("".join(d))
                if not new.endswith("\n"):
                    sys.stdout.write("\n")
    return exit_code(lin)


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    sys.exit(main())
