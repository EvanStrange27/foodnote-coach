"""仅供隔离的 iOS 模拟器验收。启动时传入临时目录、局域网地址、测试证书和端口。"""

from contextlib import closing
from datetime import date, datetime
from hashlib import sha256
from pathlib import Path
import json
import sqlite3
import ssl
import sys
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from coach_reports import publish, read_report
from health_receiver import Pairing, Receiver, create_server
from health_sync import token_hash
from xunji import Client, SHANGHAI, XunjiError


def main():
    args = sys.argv[1:]
    scroll_fixture = args[-1:] == ["--scroll-fixture"]
    chat_fixture = scroll_fixture or args[-1:] == ["--chat-fixture"]
    work, host, cert, port = args[:-1] if chat_fixture else args
    work, cert, port = Path(work), Path(cert), int(port)
    work.mkdir(parents=True, exist_ok=True)
    folder = work / "reports"
    day = date(2020, 11, 22)

    def open_db():
        db = sqlite3.connect(work / "fixture.sqlite")
        db.row_factory = sqlite3.Row
        return db

    mock_moves = [
        dict(name="杠铃卧推", sets=2, reps=8, weight=25, unit="kg", rest=90, upper=12, increment=2.5)
    ]
    plan = {"day": str(day), "split": "推", "moves": mock_moves}

    class FixtureClient(Client):
        def __init__(self, db):
            super().__init__({"templates": "isolated-unit-test"}, db)

        def read(self, action, payload, **kwargs):
            if action != "templates":
                raise AssertionError(action)
            row = self.db.execute("SELECT body FROM mock_xunji WHERE id=1").fetchone()
            return {
                "folder": {},
                "templates": [json.loads(row[0])] if row else [],
                "template_versions": {"fixture": 1} if row else {},
            }

        def post(self, action, payload, **kwargs):
            if action != "save_template":
                raise AssertionError(action)
            data = dict(payload["upserts"][0], template_id="fixture")
            with self.db:
                self.db.execute(
                    "INSERT INTO mock_xunji VALUES(1,?,?)", (payload["mutation_id"], json.dumps(data))
                )
            return {"applied": [{"template_id": "fixture", "data": data}]}

    class FixtureChat:
        """隔离会话用于验证排版、离线发件箱和指定单条重发。"""

        legacy = ("00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002")

        def __init__(self):
            from coach_chat import CoachChat

            self.refresh_count = 0
            self.ledger = CoachChat(open_db, resolve=lambda: ("fixture", "isolated-ui"))
            with closing(open_db()) as db:
                self.ledger.schema(db)
                with db:
                    for i, uid in enumerate(self.legacy):
                        db.execute(
                            "INSERT OR IGNORE INTO coach_messages(id,thread,body,state,created,error) VALUES(?,?,?,'error',?,?)",
                            (uid, "isolated-ui", ("第一条旧留言", "第二条旧留言")[i], float(i), "待手动重发"),
                        )

        def manage_failure(self, db, doc):
            return self.ledger.manage_failure(db, doc)

        def inspect(self, db):
            from coach_markdown import rich_text

            if scroll_fixture:
                self.refresh_count += 1
                lines = ["第一条历史留言", f"验收同步次数 {self.refresh_count}"]
                lines.extend(f"训练记录 {i}，这次沿用相同的重量和组间休息。" for i in range(1, 25))
                lines.extend(f"第 {i} 次在线回复" for i in range(1, self.refresh_count + 1))
                lines.append("最新一条训练反馈")
                return dict(online=True, messages=[dict(id=t, role="coach", text=t) for t in lines], requests=[])
            text = "**复盘验收**\n\n- 第一项\n- 第二项\n\n[打开验收日报](bodycoach-report://daily/2020-11-22)"
            messages = [dict(id="fixture", role="coach", text=text, html=rich_text(text))]
            requests = []
            for uid in self.legacy:
                sent = db.execute("SELECT 1 FROM fixture_messages WHERE id=?", (uid,)).fetchone()
                state, original = db.execute(
                    "SELECT state,body FROM coach_messages WHERE id=?", (uid,)
                ).fetchone()
                if not sent and state in ("error", "ignored"):
                    requests.append(
                        dict(
                            id=uid,
                            kind="nightly",
                            day=str(day),
                            feedback=True,
                            state=state,
                            error="待手动重发",
                            text=original,
                        )
                    )
            for uid, body in db.execute("SELECT id,body FROM fixture_messages WHERE done=1 ORDER BY rowid"):
                messages.append(dict(id=uid, requestID=uid, role="user", text=body))
                requests.append(dict(id=uid, state="done"))
            return dict(online=True, messages=messages, requests=requests)

        def send(self, db, doc):
            uid, body = doc["id"], doc["text"]
            if uid in self.legacy and not (doc.get("retry") and doc.get("retry_id")):
                raise ValueError("旧消息需要本人选择重发。")
            with db:
                first = db.execute(
                    "INSERT OR IGNORE INTO fixture_messages VALUES(?,?,0)", (uid, body)
                ).rowcount
            if first and body == "offline-queue-test":
                raise XunjiError("模拟电脑短时掉线")
            with db:
                db.execute("UPDATE fixture_messages SET done=1 WHERE id=?", (uid,))
                db.execute("UPDATE coach_messages SET state='done' WHERE id=?", (uid,))
            return dict(id=uid, state="done")

    class FixtureHandler(Receiver):
        def do_POST(self):
            if self.path not in ("/fixture/revise", "/fixture/offline"):
                return super().do_POST()
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            digest = token_hash(self.headers.get("Authorization", "").removeprefix("Bearer "))
            with closing(open_db()) as db:
                if not db.execute("SELECT 1 FROM health_device WHERE token_hash=?", (digest,)).fetchone():
                    return self.reply(401, {})
                if self.path == "/fixture/revise":
                    old = read_report("daily", day, folder)
                    publish(
                        db,
                        "daily",
                        day,
                        {"lead": "观察工作组余力", "plan": plan},
                        "2020-11-22T12:00:00+08:00",
                        old["version"],
                        folder,
                    )
            self.reply(200, {})
            if self.path == "/fixture/offline":
                Thread(target=self.server.shutdown, daemon=True).start()

    with closing(open_db()) as db:
        db.execute("CREATE TABLE IF NOT EXISTS mock_xunji(id INTEGER PRIMARY KEY,mutation TEXT,body TEXT)")
        if chat_fixture:
            db.execute("CREATE TABLE fixture_messages(id TEXT PRIMARY KEY, body TEXT, done INTEGER)")
        for kind, text in (
            ("daily", "第一版工作组安排"),
            ("weekly", "有两次同条件晨重"),
            ("nightly", "请记录主动作的末组余力"),
        ):
            if scroll_fixture and kind == "nightly":
                text = {"headline": "会话滚动验收", "lead": "在问教练里读最新回复和历史留言。"}
            elif chat_fixture and kind=="nightly":
                text = {"lead":text,"sections":[{"title":"训练实绩","paragraphs":[f"已登记的第 {i+1} 个工作组，按最近实际重量与次数复核。" for i in range(50)]}]}
            publish(db, kind, day, text, "2020-11-22T09:00:00+08:00", "new", folder)
    pem = cert.read_text()
    pem = pem[
        pem.index("-----BEGIN CERTIFICATE-----") : pem.index("-----END CERTIFICATE-----")
        + len("-----END CERTIFICATE-----")
    ]
    pin = sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
    pairing = Pairing(True)
    with create_server(host, port, cert, pairing, database=open_db, report_folder=folder) as server:
        server.RequestHandlerClass = FixtureHandler
        server.template_client = FixtureClient
        if chat_fixture:
            server.chat = FixtureChat()
        server.template_now = datetime(2020, 11, 22, 12, tzinfo=SHANGHAI)
        packet = dict(version=1, url=f"https://{host}:{port}", pin=pin, code=pairing.code)
        (work / "report-test-pair.json").write_text(json.dumps(packet), encoding="utf-8")
        server.serve_forever()


if __name__ == "__main__":
    main()
