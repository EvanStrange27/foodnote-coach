"""已配对设备的教练对话。目标固定为本项目日报任务绑定的会话。"""

from contextlib import closing
from datetime import date
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import shutil
import subprocess
from threading import Lock, Thread
from time import monotonic, sleep, time
from uuid import UUID

from xunji import PRIVATE, ROOT, XunjiError, encode, guide_path, read_keys


def configured_thread():
    import tomllib

    saved = PRIVATE / "coach-chat.json"
    if saved.is_file():
        target = json.loads(saved.read_text(encoding="utf-8-sig")).get("thread_id")
        if target:
            return str(UUID(target))
    root = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    task = root / "automations" / "bodybuilding-coach-daily" / "automation.toml"
    target = tomllib.loads(task.read_text(encoding="utf-8"))["target_thread_id"]
    if not target:
        raise XunjiError("日报教练会话尚未设置。")
    return target


def config():
    target = configured_thread()
    binary = shutil.which("codex")
    saved = PRIVATE / "coach-chat.json"
    if not binary and saved.exists():
        binary = json.loads(saved.read_text(encoding="utf-8-sig")).get("binary")
    if not binary or not target:
        raise XunjiError("电脑的日报教练会话暂时不可用。")
    return binary, target


class RpcError(XunjiError):
    def __init__(self, method, code, message):
        self.method = method
        self.code = code
        self.writer_busy = "already has an active writer" in message.lower()
        super().__init__(f"{method}（{code}）")


class Rpc:
    def __init__(self, binary):
        self.p = subprocess.Popen(
            [binary, "app-server", "--stdio"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.events = Queue()
        self.sequence = 0

        def read():
            try:
                for line in self.p.stdout:
                    try:
                        self.events.put(json.loads(line))
                    except ValueError:
                        continue
            finally:
                self.events.put(None)

        Thread(target=read, daemon=True).start()
        try:
            self.call(
                "initialize",
                {
                    "clientInfo": {"name": "bodycoach_ios", "version": "1.3"},
                    "capabilities": {"experimentalApi": True},
                },
            )
            self.write({"method": "initialized"})
        except BaseException:
            self.close()
            raise

    def write(self, obj):
        self.p.stdin.write(encode(obj) + "\n")
        self.p.stdin.flush()

    def receive(self, timeout):
        try:
            msg = self.events.get(timeout=max(0.01, timeout))
        except Empty:
            raise XunjiError("电脑教练连接等待超时。") from None
        if msg is None:
            raise XunjiError("电脑教练连接已关闭。")
        if "method" in msg and "id" in msg:
            self.write(
                {"id": msg["id"], "error": {"code": -32603, "message": "本项交互请在电脑的教练会话中处理。"}}
            )
        return msg

    def call(self, method, params, timeout=14):
        self.sequence += 1
        seq = self.sequence
        self.write({"id": seq, "method": method, "params": params})
        end = monotonic() + timeout
        while monotonic() < end:
            msg = self.receive(end - monotonic())
            if msg.get("id") == seq and "method" not in msg:
                if "error" in msg:
                    error = msg["error"]
                    raise RpcError(method, error.get("code"), str(error.get("message", "")))
                return msg.get("result", {})
        raise XunjiError("教练会话暂未回应。")

    def close(self):
        try:
            self.p.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.p.wait(2)
        except subprocess.TimeoutExpired:
            self.p.terminate()
            try:
                self.p.wait(2)
            except subprocess.TimeoutExpired:
                self.p.kill()


RECEIPT = re.compile(r"\n〔食记消息 ([\w-]+)〕$")
PREFIX = re.compile(r"^(\d{4}-\d\d-\d\d) (日报|睡前报告|周报)的(训练反馈|追问)\n")
KIND = {"日报": "daily", "睡前报告": "nightly", "周报": "weekly"}


def visible(thread, secrets=()):
    from coach_markdown import readable, rich_text

    messages = []
    for turn in thread.get("turns", []):
        for item in turn.get("items", []):
            typ = item.get("type")
            request_id = None
            if typ == "userMessage":
                text = "\n".join(
                    v.get("text", "") for v in item.get("content", []) if v.get("type") == "text"
                )
                if not text or text.lstrip().startswith(
                    (
                        "<codex_",
                        "<environment_context>",
                        "# AGENTS.md",
                        "<INSTRUCTIONS>",
                        "<automation_context",
                        "<heartbeat",
                    )
                ):
                    continue
                marker = RECEIPT.search(text)
                if marker:
                    request_id = marker[1].lower()
                    text = PREFIX.sub("", text[: marker.start()], count=1)
                role = "user"
            elif typ == "agentMessage" and item.get("phase") in ("final_answer", None):
                text = item.get("text", "")
                role = "coach"
            else:
                continue
            for s in secrets:
                text = text.replace(s, "[已隐藏]")
            text = re.sub(r"(?i)\bBearer[ \t]+[A-Za-z0-9._~-]+", "[已隐藏]", text)
            text = (readable(text) if role == "coach" else text).strip()[:16000]
            if text:
                messages.append(
                    {
                        "id": str(item.get("id") or str(turn.get("id")) + role),
                        "role": role,
                        "text": text,
                        "html": None,
                        "requestID": request_id,
                    }
                )
    recent = messages[-32:]
    for message in recent:
        if message["role"] == "coach":
            message["html"] = rich_text(message["text"])
    return recent


class CoachChat:
    def __init__(self, database, resolve=config):
        self.database = database
        self.resolve = resolve
        self.lock = Lock()
        self.read_lock = Lock()
        self.worker = None
        self.last = 0.0
        self.cached = None
        self.schema_lock = Lock()
        self.schema_ready = False
        self.cached_target = None

    def schema(self, db):
        with self.schema_lock, db:
            if self.schema_ready:
                return
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS coach_messages(
                id TEXT PRIMARY KEY, thread TEXT, body TEXT NOT NULL, state TEXT NOT NULL, created REAL NOT NULL, error TEXT)""")
            columns = {r[1] for r in db.execute("PRAGMA table_info(coach_messages)")}
            for field in ("stage", "queue_id", "turn_id", "retry_id", "prior_turn", "dispatch_id"):
                if field not in columns:
                    db.execute("ALTER TABLE coach_messages ADD COLUMN " + field + " TEXT")
            db.execute("""CREATE TABLE IF NOT EXISTS coach_failure_actions(
                operation_id TEXT PRIMARY KEY, message_id TEXT NOT NULL, action TEXT NOT NULL)""")
            self.schema_ready = True

    def thread(self, rpc, target, turns):
        result = rpc.call("thread/read", {"threadId": target, "includeTurns": turns}, 30)["thread"]
        if result["id"] != target or Path(result["cwd"]).resolve() != ROOT.resolve():
            raise XunjiError("日报会话与配对项目不符。")
        return result

    def inspect(self, db, force=False):
        try:
            binary, target = self.resolve()
        except (XunjiError, OSError, ValueError, KeyError):
            binary = None
            try:
                target = configured_thread()
            except (OSError, ValueError, KeyError, XunjiError):
                return {"online": False, "messages": [], "requests": []}
        with self.read_lock:
            if target != self.cached_target:
                self.cached_target, self.cached = target, None
            if not binary:
                self.cached = {"online": False, "messages": (self.cached or {}).get("messages", [])}
            elif force or self.cached is None or monotonic() - self.last > 4:
                try:
                    with closing(Rpc(binary)) as rpc:
                        thread = self.thread(rpc, target, True)
                    secrets = read_keys(guide_path()).values()
                    self.cached = {"online": True, "messages": visible(thread, secrets)}
                except (XunjiError, OSError, ValueError, KeyError):
                    self.cached = {"online": False, "messages": (self.cached or {}).get("messages", [])}
                self.last = monotonic()
        self.schema(db)
        rows = db.execute(
            """SELECT id,state,error,body,stage,created FROM coach_messages WHERE thread=?
            AND state!='deleted' AND (state!='done' OR id IN (SELECT id FROM coach_messages WHERE thread=?
            ORDER BY created DESC LIMIT 32)) ORDER BY created""",
            (target, target),
        )
        items = []
        for uid, state, error, body, stage, created in rows:
            prefix = PREFIX.match(body)
            if prefix:
                items.append(
                    dict(
                        id=uid,
                        state=state,
                        error=error,
                        stage=stage,
                        created=created,
                        day=prefix[1],
                        kind=KIND[prefix[2]],
                        feedback=prefix[3] == "训练反馈",
                        text=RECEIPT.sub("", body[prefix.end() :]),
                    )
                )
        if any(x["state"] in ("queued", "sending") for x in items):
            self.start()
        hidden = {
            r[0]
            for r in db.execute(
                "SELECT id FROM coach_messages WHERE thread=? AND state IN ('ignored','deleted')", (target,)
            )
        }
        shown = [m for m in self.cached["messages"] if m.get("requestID") not in hidden]
        return {**self.cached, "messages": shown, "requests": items}

    def target(self):
        try:
            return self.resolve()[1]
        except (OSError, ValueError, KeyError, XunjiError):
            return configured_thread()

    def manage_failure(self, db, doc):
        """只管理失败收件记录；动作编号保证断线重试也只生效一次。"""
        uid, operation = str(UUID(doc["id"])), str(UUID(doc["operation_id"]))
        action = doc.get("action")
        if action not in ("ignore", "restore", "delete") or (
            action == "delete" and doc.get("confirmed") is not True
        ):
            raise ValueError("请确认对这条失败留言的操作。")
        self.schema(db)
        target = self.target()
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT state FROM coach_messages WHERE id=? AND thread=?", (uid, target)
            ).fetchone()
            if not row:
                return {"id": uid, "state": "absent"}
            state = row[0]
            prior = db.execute(
                "SELECT message_id,action FROM coach_failure_actions WHERE operation_id=?", (operation,)
            ).fetchone()
            if prior:
                if tuple(prior) != (uid, action):
                    raise ValueError("操作编号与原请求不符。")
                return {"id": uid, "state": state}
            if action == "delete" and state in ("ignored", "error"):
                state = "deleted"
                db.execute(
                    """UPDATE coach_messages SET state=?,body='',error=NULL,stage=NULL,queue_id=NULL,
                    turn_id=NULL,retry_id=NULL,prior_turn=NULL,dispatch_id=NULL WHERE id=?""",
                    (state, uid),
                )
            elif (action, state) in (("ignore", "error"), ("restore", "ignored")):
                state = "ignored" if action == "ignore" else "error"
                db.execute("UPDATE coach_messages SET state=? WHERE id=?", (state, uid))
            db.execute("INSERT INTO coach_failure_actions VALUES(?,?,?)", (operation, uid, action))
        return {"id": uid, "state": state}

    def send(self, db, doc):
        self.schema(db)
        uid = str(UUID(doc["id"]))
        text = doc["text"]
        if not isinstance(text, str) or not 0 < len(text.strip()) <= 4000:
            raise ValueError
        kind = doc.get("kind")
        day = date.fromisoformat(doc["day"])
        if kind not in ("daily", "nightly", "weekly"):
            raise ValueError
        target = self.target()
        prefix = f"{day} " + {"daily": "日报", "nightly": "睡前报告", "weekly": "周报"}[kind]
        prompt = (
            prefix + "的训练反馈\n" if doc.get("feedback") is True else prefix + "的追问\n"
        ) + text.strip()
        prompt += f"\n〔食记消息 {uid}〕"
        with db:
            db.execute(
                "INSERT OR IGNORE INTO coach_messages(id,thread,body,state,created) VALUES(?,?,?,'queued',?)",
                (uid, target, prompt, time()),
            )
            row = db.execute(
                "SELECT thread,body,state,retry_id FROM coach_messages WHERE id=?", (uid,)
            ).fetchone()
            if row[0] == target and row[2] == "deleted":
                return {"id": uid, "state": "deleted"}
            if row[0] != target or row[1] != prompt:
                raise ValueError
            if doc.get("retry") is True:
                retry_id = str(UUID(doc["retry_id"]))
                if row[2] == "error" and retry_id != row[3]:
                    db.execute(
                        """UPDATE coach_messages SET state='queued',error=NULL,retry_id=?,
                        prior_turn=CASE WHEN stage='回复中断' THEN turn_id ELSE prior_turn END,
                        dispatch_id=CASE WHEN stage='回复中断' THEN ? ELSE dispatch_id END,
                        queue_id=CASE WHEN stage='回复中断' THEN NULL ELSE queue_id END,
                        turn_id=CASE WHEN stage='回复中断' THEN NULL ELSE turn_id END, stage='等待电脑投递' WHERE id=?""",
                        (retry_id, retry_id, uid),
                    )
                    row = (target, prompt, "queued")
        self.start()
        return {"id": uid, "state": row[2]}

    def start(self):
        with self.lock:
            if self.worker and self.worker.is_alive():
                return
            self.worker = Thread(target=self.run, daemon=True)
            self.worker.start()

    def deliver(self, db, binary, target, uid, prompt):
        stage = "连接教练"

        def save(label, **values):
            nonlocal stage
            stage = label
            fields = {"stage": label, **values}
            with db:
                db.execute(
                    "UPDATE coach_messages SET " + ",".join(k + "=?" for k in fields) + " WHERE id=?",
                    (*fields.values(), uid),
                )

        try:
            save(stage, state="sending", error=None)
            with closing(Rpc(binary)) as rpc:
                queued, turn_id, old_turn, dispatch = db.execute(
                    "SELECT queue_id,turn_id,prior_turn,dispatch_id FROM coach_messages WHERE id=?", (uid,)
                ).fetchone()
                dispatch = dispatch or uid
                interrupted_since = None
                owner_probe_at = 0.0
                owns_thread = False
                end = monotonic() + 1200
                while monotonic() < end:
                    snapshot = self.thread(rpc, target, True)
                    turns = snapshot.get("turns", [])
                    if old_turn:
                        boundary = next((i for i, t in enumerate(turns) if t["id"] == old_turn), -1)
                        turns = turns[boundary + 1 :]
                    found = next(
                        (
                            turn
                            for turn in reversed(turns)
                            if turn["id"] == turn_id
                            or any(
                                i.get("type") == "userMessage"
                                and (
                                    str(i.get("id", "")).lower() == dispatch
                                    or any(
                                        c.get("text", "").endswith("〔食记消息 " + uid + "〕")
                                        for c in i.get("content", [])
                                    )
                                )
                                for i in turn.get("items", [])
                            )
                        ),
                        None,
                    )
                    if found:
                        turn_id = found["id"]
                        status = found.get("status")
                        answered = any(
                            i.get("type") == "agentMessage"
                            and i.get("phase") in ("final_answer", None)
                            and i.get("text", "").strip()
                            for i in found.get("items", [])
                        )
                        if status == "completed" and answered:
                            save("已回复", state="done", turn_id=turn_id)
                            return
                        if status in ("failed", "interrupted", "cancelled"):
                            # 另一个写入端仍工作时，只读的暂存副本可能暂列 interrupted。
                            interrupted_since = interrupted_since or monotonic()
                            if monotonic() - interrupted_since >= 90:
                                terminal = (
                                    owns_thread
                                    or found.get("completedAt") is not None
                                    or bool(found.get("error"))
                                )
                                if terminal:
                                    save("回复中断", turn_id=turn_id)
                                    raise XunjiError("教练本次回复中断")
                                if monotonic() >= owner_probe_at:
                                    owner_probe_at = monotonic() + 60
                                    try:
                                        rpc.call(
                                            "thread/resume",
                                            {"threadId": target, "cwd": str(ROOT), "excludeTurns": True},
                                            45,
                                        )
                                        owns_thread = True
                                    except RpcError as exc:
                                        if not exc.writer_busy:
                                            raise
                        else:
                            interrupted_since = None
                        if stage != "教练处理中":
                            save("教练处理中", turn_id=turn_id)
                    else:
                        stage = "核对会话队列"
                        cursor = None
                        item = None
                        while True:
                            params = {"threadId": target}
                            if cursor:
                                params["cursor"] = cursor
                            page = rpc.call("thread/queue/list", params, 30)
                            item = next(
                                (s for s in page["data"] if s["clientUserMessageId"] == dispatch), None
                            )
                            cursor = page.get("nextCursor")
                            if item or not cursor:
                                break
                        if not item and not queued and not turn_id:
                            save("投递到教练会话")
                            answer = rpc.call(
                                "thread/queue/add",
                                {
                                    "threadId": target,
                                    "clientUserMessageId": dispatch,
                                    "input": [{"type": "text", "text": prompt}],
                                },
                                30,
                            )
                            item = answer["queuedSubmission"]
                        if item:
                            if item["id"] != queued:
                                queued = item["id"]
                                save("电脑已收到", queue_id=queued)
                            if not any(t.get("status") == "inProgress" for t in snapshot.get("turns", [])):
                                if not owns_thread:
                                    try:
                                        rpc.call(
                                            "thread/resume",
                                            {"threadId": target, "cwd": str(ROOT), "excludeTurns": True},
                                            45,
                                        )
                                        owns_thread = True
                                    except RpcError as exc:
                                        if not exc.writer_busy:
                                            raise
                                if owns_thread:
                                    # 桌面也可能刚取走此项；先回看持久会话再决定后续动作。
                                    try:
                                        started = rpc.call(
                                            "thread/queue/start",
                                            {"threadId": target, "queuedSubmissionId": queued},
                                            30,
                                        )
                                    except RpcError:
                                        if any(
                                            q["id"] == queued
                                            for q in rpc.call("thread/queue/list", {"threadId": target})[
                                                "data"
                                            ]
                                        ):
                                            raise
                                    else:
                                        turn_id = started["turn"]["id"]
                                        save("教练处理中", turn_id=turn_id)
                    sleep(3)
                raise XunjiError("等待回复超时，可重试核对原消息")
        except (XunjiError, OSError, KeyError, ValueError) as exc:
            detail = str(exc) if isinstance(exc, (RpcError, XunjiError)) else type(exc).__name__
            save(stage, state="error", error=f"{stage}时遇到问题：{detail}。可重试原消息。")
        finally:
            self.last = 0

    def run(self):
        with closing(self.database()) as db:
            self.schema(db)
            while True:
                with self.lock:
                    if not db.execute(
                        "SELECT 1 FROM coach_messages WHERE state IN ('queued','sending') LIMIT 1"
                    ).fetchone():
                        self.worker = None
                        return
                    try:
                        binary, target = self.resolve()
                    except (OSError, ValueError, KeyError, XunjiError):
                        self.worker = None
                        return
                    row = db.execute(
                        """SELECT id,body FROM coach_messages WHERE thread=?
                        AND state IN ('queued','sending') ORDER BY created LIMIT 1""",
                        (target,),
                    ).fetchone()
                    if not row:
                        self.worker = None
                        return
                self.deliver(db, binary, target, *row)
