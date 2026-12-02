"""发布独立 HTML，每份报告使用文件内容的 SHA-256 作为修订版本。"""

from datetime import date, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from report_view import TITLES, render
from xunji import PRIVATE, SHANGHAI, XunjiError


REPORT_DIR = PRIVATE / "reports" / "教练"
FILENAME = re.compile(r"(日报|睡前报告|周报)-(\d{4}-\d{2}-\d{2})\.html")
CONTENT = re.compile(r'<script type="application/json" id="coach-content">(.*?)</script>', re.S)


class ReportConflict(XunjiError):
    pass


def save_text(path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fp = NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False)
    temp = Path(fp.name)
    try:
        with fp:
            fp.write(value)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def report_path(kind, day, folder=REPORT_DIR):
    return folder / f"{TITLES[kind]}-{day.isoformat()}.html"


def read_report(kind, day, folder=REPORT_DIR):
    path = report_path(kind, day, folder)
    try:
        with path.open("rb") as fp:
            data = fp.read()
            stamp = os.fstat(fp.fileno()).st_mtime
    except FileNotFoundError:
        return None
    report = {
        "kind": kind,
        "day": day.isoformat(),
        "version": sha256(data).hexdigest(),
        "updated": datetime.fromtimestamp(stamp, SHANGHAI).isoformat(timespec="seconds"),
        "html": data.decode("utf-8"),
    }
    report["planAvailable"] = kind == "daily" and bool((content(report).get("plan") or {}).get("moves"))
    return report


def content(report):
    if report is None:
        return None
    match = CONTENT.search(report["html"])
    if not match:
        raise XunjiError("报告缺少可修订的正文数据。")
    return json.loads(match[1])


def text_document(body):
    sections = []
    for line in body.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("# "):
            continue
        if line.startswith(("## ", "### ")):
            sections.append({"title": line.lstrip("# "), "paragraphs": []})
            continue
        if not sections:
            sections.append({"title": "教练记录", "paragraphs": []})
        sections[-1]["paragraphs"].append(line.removeprefix("- ").replace("**", ""))
    return {"sections": sections}


def published(folder=REPORT_DIR):
    kinds = {title: kind for kind, title in TITLES.items()}
    result = []
    for path in folder.glob("*.html"):
        match = FILENAME.fullmatch(path.name)
        if match and path.is_file() and not path.is_symlink():
            try:
                day = date.fromisoformat(match[2])
            except ValueError:
                continue
            result.append((day, kinds[match[1]]))
    return sorted(result, reverse=True)


def publish(db, kind, day, body, cutoff, base, folder=REPORT_DIR):
    if isinstance(body, str):
        if not body.strip():
            raise XunjiError("报告正文不能为空。")
        body = text_document(body)
    if not isinstance(body, dict) or not (body.get("sections") or body.get("lead") or body.get("plan")):
        raise XunjiError("报告需要摘要、章节或训练处方。")
    cutoff = datetime.fromisoformat(cutoff)
    if cutoff.utcoffset() is None:
        raise XunjiError("数据截止时间需要带时区。")
    local = cutoff.astimezone(SHANGHAI)
    html = render(kind, day, local.strftime("%Y-%m-%d %H:%M"), body)
    if len(html.encode("utf-8")) > 600_000:
        raise XunjiError("单份报告超过 600 KB，请缩短正文或图表。")
    # 所有发布者共用 SQLite 写锁。读取端始终看到完整的旧文件或新文件。
    with db:
        db.execute("BEGIN IMMEDIATE")
        current = read_report(kind, day, folder)
        if current and current["html"] == html:
            return current
        if (current["version"] if current else "new") != base:
            raise ReportConflict("报告已有其他修订。请重新读取正文和版本，合并补充后发布。")
        save_text(report_path(kind, day, folder), html)
        return read_report(kind, day, folder)


def restyle(db, folder=REPORT_DIR):
    revisions = []
    for day, kind in published(folder):
        old = read_report(kind, day, folder)
        stamp = re.search(r"<footer[^>]*>数据截至 (\d{4}-\d\d-\d\d \d\d:\d\d)", old["html"])
        if not stamp:
            raise XunjiError("历史报告缺少原始数据截止时间。")
        cutoff = datetime.fromisoformat(stamp[1]).replace(tzinfo=SHANGHAI)
        report = publish(db, kind, day, content(old), cutoff.isoformat(), old["version"], folder)
        revisions.append(dict(day=str(day), kind=kind, version=report["version"], cutoff=stamp[1]))
    return revisions


def migrate(db, folder=REPORT_DIR):
    imported = []
    for path in folder.glob("*.md"):
        match = FILENAME.fullmatch(path.with_suffix(".html").name)
        if not match or path.is_symlink():
            continue
        day = date.fromisoformat(match[2])
        kind = next(k for k, v in TITLES.items() if v == match[1])
        if read_report(kind, day, folder):
            continue
        old = path.read_text(encoding="utf-8-sig")
        stamp = re.search(r"数据截至 (\d{4}-\d{2}-\d{2} \d\d:\d\d)", old)
        cutoff = (
            datetime.fromisoformat(stamp[1]).replace(tzinfo=SHANGHAI)
            if stamp
            else datetime.fromtimestamp(path.stat().st_mtime, SHANGHAI)
        )
        publish(db, kind, day, old, cutoff.isoformat(), "new", folder)
        imported.append(path.with_suffix(".html").name)
    return imported


def reports_page(request, folder=REPORT_DIR, page_size=12):
    if not isinstance(request, dict) or set(request) != {"known"} or not isinstance(request["known"], dict):
        raise ValueError("缺少已下载的报告版本。")
    known = request["known"]
    page = []
    for day, kind in published(folder):
        item = read_report(kind, day, folder)
        if item is None or known.get(f"{kind}/{day}") == item["version"]:
            continue
        if len(page) == page_size:
            return {"reports": page, "more": True}
        page.append(item)
    return {"reports": page, "more": False}
