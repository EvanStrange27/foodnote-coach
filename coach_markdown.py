"""把教练正文和报告链接转成离线可读的 HTML。"""

from html import escape
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt
from coach_reports import FILENAME, REPORT_DIR, TITLES

# 运行器只在回复末尾附加控制块；代码围栏和普通正文均原样保留。
HEARTBEAT = re.compile(
    r"(?ms)(?:^|\n)[ \t]*<heartbeat>\s*<automation_id>[^<>]+</automation_id>\s*<decision>[^<>]+</decision>(?:\s*<message>.*?</message>)?\s*</heartbeat>\s*\Z"
)
LOCAL_LINK = re.compile(r"\[([^\]\n]+)\]\((?:<([^>\n]+)>|([^)\n]+))\)")
KINDS = {title: kind for kind, title in TITLES.items()}


def readable(text, folder=REPORT_DIR):
    tail = HEARTBEAT.search(text)
    if tail and not re.search(r"(?m)^\s*(?:\x60{3,}|~{3,})", text[tail.start() :]):
        text = text[: tail.start()].rstrip()

    def report_link(m):
        target = unquote(m[2] or m[3]).strip().replace("\\", "/")
        if target.startswith("file:///"):
            target = target.removeprefix("file:///")
        if not (re.match(r"^[A-Za-z]:/", target) or target.startswith("/")):
            return m[0]
        path = Path(target)
        match = FILENAME.fullmatch(path.name)
        if match and path.parent == folder.absolute():
            return f"[{m[1]}](bodycoach-report://{KINDS[match[1]]}/{match[2]})"
        return m[1]

    return LOCAL_LINK.sub(report_link, text).strip()


def rich_text(text):
    md = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table")

    def link(tokens, idx, options, env):
        target = tokens[idx].attrGet("href") or ""
        try:
            web = urlsplit(target)
        except ValueError:
            return "<a>"
        if (web.scheme == "https" and web.hostname) or re.fullmatch(
            r"bodycoach-report://(?:daily|nightly|weekly)/\d{4}-\d\d-\d\d", target
        ):
            return '<a href="' + escape(target, quote=True) + '">'
        return "<a>"

    md.renderer.rules["link_open"] = link
    md.renderer.rules["image"] = lambda tokens, i, options, env: escape(tokens[i].content)
    return md.render(text)
