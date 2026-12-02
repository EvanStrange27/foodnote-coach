"""训记的固定接口、凭据和本地快照。只依赖 Python 标准库。"""

from __future__ import annotations

import gzip
import hashlib
from http.client import HTTPException
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


ROOT = Path(__file__).resolve().parent
PRIVATE = ROOT / "private"
SHANGHAI = ZoneInfo("Asia/Shanghai")
API = "https://api.xunjiapp.cn"
TRAIN = "https://trains.xunjiapp.cn"
EAT = "https://eatings.xunjiapp.cn"
ROUTES = {
    "training": ("training", TRAIN + "/api_trains_for_llm_v2"),
    "plans": ("training", API + "/open/plan/query_gzip"),
    "food": ("food", EAT + "/open/food/query_gzip"),
    "food_templates": ("food", EAT + "/open/food/templates/list_gzip"),
    "search": ("search", API + "/open_agent/food/search_gzip"),
    "body": ("body", API + "/open/body/query_gzip"),
    "templates": ("templates", TRAIN + "/api_agent_templates_sync_for_llm_v2"),
    "save_body": ("body", API + "/open/body/upsert_gzip"),
    "save_food": ("food", EAT + "/open/food/upsert_gzip"),
    "save_template": ("templates", TRAIN + "/api_agent_templates_mutate_for_llm_v1"),
    "custom_food": ("food", EAT + "/open/food/custom/upsert_gzip"),
}
READS = {"training", "plans", "food", "food_templates", "search", "body", "templates"}


class XunjiError(Exception):
    pass


class XunjiRejected(XunjiError):
    """服务端明确拒绝此次请求。"""


def day_now():
    return datetime.now(SHANGHAI).date()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def read_keys(guide):
    source = Path(guide).read_text(encoding="utf-8-sig")
    keys = {}
    for section in re.split(r"(?m)^# ", source):
        heading, _, contents = section.partition("\n")
        matches = list(dict.fromkeys(re.findall(r"\bBearer[ \t]+([A-Za-z0-9._~-]+)", contents)))
        if not matches:
            continue
        if "训练数据" in heading:
            keys["training"] = matches[0]
        elif "饮食数据" in heading:
            keys["food"] = matches[0]
            if len(matches) > 1:
                keys["search"] = matches[1]
        elif "身体数据" in heading:
            keys["body"] = matches[0]
        elif "个人模版" in heading or "个人模板" in heading:
            keys["templates"] = matches[0]
    if not keys:
        raise XunjiError("文档中没有识别到训记授权段落。请指定从 App 导出的指南。")
    return keys


def guide_path():
    path = os.getenv("XUNJI_GUIDE")
    if not path:
        pointer = PRIVATE / "guide-path.txt"
        if not pointer.exists():
            raise XunjiError("请先运行 python coach.py use-guide 指南路径。")
        path = pointer.read_text(encoding="utf-8").strip()
    return Path(path)


def open_store():
    PRIVATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(PRIVATE / "coach.sqlite3", timeout=25)
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE IF NOT EXISTS snapshots (
            owner TEXT NOT NULL, action TEXT NOT NULL, query TEXT NOT NULL,
            fetched TEXT NOT NULL, result TEXT NOT NULL, valid INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY (owner, action, query)
        );
        CREATE TABLE IF NOT EXISTS drafts (
            id TEXT PRIMARY KEY, owner TEXT NOT NULL, action TEXT NOT NULL,
            payload TEXT NOT NULL, preview TEXT NOT NULL, state TEXT NOT NULL,
            result TEXT, created TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS revisions (
            owner TEXT NOT NULL, action TEXT NOT NULL, revision INTEGER NOT NULL,
            PRIMARY KEY (owner, action)
        );
    """)
    return db


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Client:
    def __init__(self, keys, db):
        self.keys = keys
        self.db = db
        self.http = build_opener(NoRedirect())

    def key(self, action):
        scope = ROUTES[action][0]
        if scope not in self.keys:
            raise XunjiError(f"当前指南缺少 {scope} 凭据。")
        return self.keys[scope]

    def owner(self, action):
        return hashlib.sha256(self.key(action).encode()).hexdigest()

    def post(self, action, payload, *, retry_read=False):
        token = self.key(action)
        req = Request(ROUTES[action][1], data=encode(payload).encode("utf-8"), method="POST",
                      headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                               "Accept-Encoding": "gzip", "User-Agent": "BodyBuilding/1.0"})
        for attempt in range(2):
            try:
                with self.http.open(req, timeout=22) as response:
                    status, raw = response.status, response.read()
            except HTTPError as exc:
                try:
                    with exc:
                        status, raw = exc.code, exc.read()
                except (OSError, HTTPException):
                    raise XunjiError(f"{action} 的 HTTP 错误响应中途断开。") from None
            except (URLError, OSError, HTTPException) as exc:
                raise XunjiError(f"{action} 网络连接失败（{type(exc).__name__}）：{exc}") from None
            try:
                if raw.startswith(b"\x1f\x8b"):
                    raw = gzip.decompress(raw)
                if any(secret.encode() in raw for secret in self.keys.values()):
                    raise XunjiError(f"{action} 响应包含凭据，已停止保存或显示。")
                result = json.loads(raw)
            except (EOFError, OSError, ValueError, UnicodeError):
                raise XunjiError(f"{action} 收到 HTTP {status}，响应不是可解析的 JSON。") from None
            if isinstance(result, dict):
                # 训练、官方计划及模版的成功响应不一定含 success 字段。
                ok = result.get("success") is not False and "res" in result
                if action in {"body", "food", "food_templates", "search", "save_body", "save_food", "custom_food"}:
                    ok = result.get("success") is True and "res" in result
                if status == 200 and ok and result["res"] is not None:
                    return result["res"]
                if status == 200 and action == "templates" and result.get("success") is not False and "folder" in result and "templates" in result:
                    return result
                if status == 200 and action == "save_template" and result.get("success") is not False and isinstance(result.get("applied"),list):
                    return result
                fallback = result.get("res") if isinstance(result.get("res"), str) else "响应结构不符"
                message = str(next((result[k] for k in ("message", "msg", "error", "err") if result.get(k)), fallback))
                for secret in self.keys.values():
                    message = message.replace(secret, "[已隐藏]")
                delay = result.get("retry_after_ms")
                if delay is None and isinstance(result.get("res"), dict):
                    delay = result["res"].get("retry_after_ms")
                if "too frequent" in message.lower() or status == 429:
                    default_delay = 30.0 if action == "training" and payload.get("include_full_data") else 15.0
                    try:
                        seconds = float(delay) / 1000 if delay is not None else default_delay
                    except (ValueError, TypeError):
                        seconds = default_delay
                    if retry_read and attempt == 0 and 0 <= seconds <= 59 and math.isfinite(seconds):
                        time.sleep(seconds + 0.25)
                        continue
                    message += f"（建议等待 {seconds:g} 秒）"
            else:
                message = "响应结构不符"
            rejected = isinstance(result, dict) and result.get("success") is False and status < 500
            if action=="save_template" and isinstance(result,dict) and status<500 and (result.get("err") or result.get("error")):
                rejected=True
            error = XunjiRejected if rejected else XunjiError
            raise error(f"{action}：HTTP {status}，{message[:260]}")

    def invalidate(self, action):
        # 与写入回执处于同一个 SQLite 事务，仍然保留旧快照供本地核对。
        scope = self.owner(action), action
        self.db.execute("UPDATE snapshots SET valid=0 WHERE owner=? AND action=?", scope)
        self.db.execute("""INSERT INTO revisions VALUES(?,?,1) ON CONFLICT(owner,action)
                           DO UPDATE SET revision=revision+1""", scope)

    def read(self, action, payload, *, refresh=False):
        if action not in READS:
            raise ValueError("read 只接受查询接口")
        params = self.owner(action), action, encode(payload)
        row = self.db.execute("SELECT fetched,result FROM snapshots WHERE owner=? AND action=? AND query=? AND valid=1", params).fetchone()
        if row and not refresh and action != "templates":
            when = datetime.fromisoformat(row["fetched"]).date()
            end = payload.get("datestr") or payload.get("end_date")
            if when == day_now() or (action in {"training", "body", "food"} and end and end < when.isoformat()):
                return json.loads(row["result"])
        revision_sql = "SELECT COALESCE((SELECT revision FROM revisions WHERE owner=? AND action=?),0)"
        revision = self.db.execute(revision_sql, params[:2]).fetchone()[0]
        result = self.post(action, payload, retry_read=True)
        with self.db:
            # 较早发起的读取不能覆盖并发提交刚刚失效的缓存。
            stamp = datetime.now(SHANGHAI).isoformat()
            saved = self.db.execute("INSERT OR REPLACE INTO snapshots(owner,action,query,fetched,result) "
                            "SELECT ?,?,?,?,? WHERE (" + revision_sql + ")=?",
                            (*params, stamp, encode(result), *params[:2], revision))
            if saved.rowcount and action == "food":
                from nutrition_goals import remember
                remember(self.db, params[0], payload, result, stamp)
        return result
