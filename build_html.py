#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 Markdown 渲染为单文件 HTML（自包含样式 + 左侧目录导航）

用法：
  python3 build_html.py            # 渲染 指数投资分析Skill方案.md -> .html
  python3 build_html.py <src.md> <out.html> <标题> <副标题>
"""
import re, sys, pathlib, markdown

# M-17：直接 CLI/被 sync.py 子进程调用时输出 UTF-8（父进程已显式按 UTF-8 捕获）。
try:
    import config
    config.ensure_utf8_stdio()
except Exception:  # noqa: BLE001
    pass

# ⚠️ 默认目录必须是「本脚本所在目录」，不能写死一个绝对路径。
# v72 之前这里写死 `/workspace/指数投资分析技能`，于是在任何别的检出位置
# （/tmp/iia、CI 的 worktree、别人克隆下来的路径）直接跑就是
# `FileNotFoundError: '/workspace/指数投资分析技能/指数投资分析Skill方案.md'`。
# 而 release.py 的第②步就是调这个脚本 —— 也就是说发布链在非默认路径下**第一步就死**，
# 报的还是一个与人无关的「文件不存在」。
# 写死绝对路径这个错和 E94 同类：**同一个事实存了两份，其中一份会过期**。
BASE = pathlib.Path(__file__).resolve().parent
if len(sys.argv) >= 5:
    src = pathlib.Path(sys.argv[1]); out = pathlib.Path(sys.argv[2])
    doc_title, doc_sub = sys.argv[3], sys.argv[4]
else:
    src = BASE / "指数投资分析Skill方案.md"
    out = BASE / "指数投资分析Skill方案.html"
    doc_title = "指数投资分析技能 · 架构方案"
    doc_sub = None
md = src.read_text(encoding="utf-8")
if not doc_sub:
    _m = re.search(r"\*\*版本\s*(\d+)\*\*", md)
    doc_sub = f"架构方案 v{_m.group(1)}" if _m else "架构方案"

body = markdown.markdown(md, extensions=["tables", "fenced_code", "toc", "sane_lists", "attr_list"])

# 提取 h2/h3 生成侧边导航（toc 扩展已生成 id 属性）
toc = []
for m in re.finditer(r'<h([23])\s+id="([^"]+)"[^>]*>(.*?)</h\1>', body):
    lvl, anchor, title = int(m.group(1)), m.group(2), m.group(3)
    text = re.sub(r'<[^>]+>', '', title)
    toc.append((lvl, anchor, text))
toc_html = "\n".join(
    f'<a class="lv{l}" href="#{a}">{t}</a>' for l, a, t in toc
)

CSS = """
:root{--fg:#1a1a1a;--muted:#5b6470;--line:#e3e8ee;--accent:#0b62d6;
--warn-bg:#fff6e5;--warn-bd:#f0b429;--code:#f6f8fa;}
*{box-sizing:border-box}
body{margin:0;background:#f4f6f9;color:var(--fg);
font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
line-height:1.75;font-size:15.5px;display:flex}
nav{width:270px;flex:0 0 270px;height:100vh;position:sticky;top:0;overflow-y:auto;
background:#1f2430;padding:22px 16px;font-size:13px}
nav a{display:block;color:#9aa7b8;text-decoration:none;padding:5px 10px;border-radius:5px;
border-left:3px solid transparent;line-height:1.4}
nav a:hover{background:#2c3340;color:#fff}
nav a.lv3{padding-left:24px;font-size:12.3px;color:#7d8a9c}
nav .brand{color:#fff;font-weight:800;font-size:14.5px;margin-bottom:16px;padding-left:10px;
letter-spacing:.3px;border-bottom:1px solid #333c4a;padding-bottom:14px}
.wrap{flex:1;min-width:0;max-width:1000px;padding:44px 52px 100px;background:#fff;
box-shadow:0 2px 24px rgba(16,24,40,.08);min-height:100vh}
h1{font-size:29px;font-weight:800;margin:0 0 8px;letter-spacing:-.5px}
h2{font-size:22px;font-weight:750;margin:52px 0 16px;padding-bottom:10px;border-bottom:2px solid var(--line);
scroll-margin-top:20px}
h3{font-size:17.5px;font-weight:700;margin:32px 0 12px;color:#111;scroll-margin-top:20px}
p{margin:10px 0}
blockquote{margin:16px 0;padding:12px 18px;background:var(--warn-bg);border-left:4px solid var(--warn-bd);
border-radius:0 6px 6px 0;color:#5c4708;font-size:14.5px}
blockquote p{margin:4px 0}
table{width:100%;border-collapse:collapse;margin:18px 0;font-size:13.6px;display:block;overflow-x:auto}
thead th{background:#f0f3f7;font-weight:700;text-align:left;white-space:nowrap}
th,td{border:1px solid var(--line);padding:8px 11px;vertical-align:top}
tbody tr:nth-child(even){background:#fafbfc}
code{background:var(--code);padding:2px 6px;border-radius:4px;font-size:13px;
font-family:"SF Mono",Menlo,Consolas,monospace;color:#c7254e}
pre{background:#1f2430;color:#e6edf3;padding:16px 18px;border-radius:8px;overflow-x:auto;font-size:13px;line-height:1.6}
pre code{background:none;color:inherit;padding:0}
hr{border:none;border-top:1px solid var(--line);margin:44px 0}
strong{font-weight:700;color:#111}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
ol,ul{padding-left:26px}
li{margin:5px 0}
@media(max-width:900px){nav{display:none}.wrap{padding:26px 18px 60px;max-width:100%}h1{font-size:23px}}
"""

HTML = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{doc_title}</title>
<style>{CSS}</style>
</head>
<body>
<nav>
<div class="brand">{doc_title}<br><span style="font-weight:400;font-size:12px;color:#7d8a9c">{doc_sub}</span></div>
{toc_html}
</nav>
<div class="wrap">
{body}
</div>
</body>
</html>
"""

out.write_text(HTML, encoding="utf-8")
print(f"OK -> {out}  ({out.stat().st_size} bytes, {len(toc)} 个导航项)")
