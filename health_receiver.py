"""电脑局域网 HTTPS 接收端。生成的配对码只在当前接收进程短时有效。"""

from contextlib import closing
from datetime import datetime, timedelta, timezone
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
import json
import os
import re
import secrets
import socket
import sqlite3
import ssl
import tempfile
from threading import Lock, Thread
from time import monotonic

from health_sync import apply_batch, lan_address, schema, token_hash
from coach_reports import REPORT_DIR, reports_page
import food_labels
from xunji import PRIVATE, XunjiError, encode, open_store


def identity(folder, host):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / f"receiver-{host}.pem"
    if not path.exists():
        now = datetime.now(timezone.utc)
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "BodyBuilding LAN")])
        cert = (
            x509.CertificateBuilder()
            .subject_name(name)
            .issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=365))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address(host))]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .sign(key, hashes.SHA256())
        )
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as tmp:
            tmp.write(cert.public_bytes(serialization.Encoding.PEM))
            tmp.write(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            )
        try:
            try:
                os.link(tmp.name, path)
            except FileExistsError:
                pass
        finally:
            os.unlink(tmp.name)
    cert = x509.load_pem_x509_certificate(path.read_bytes())
    if cert.not_valid_after_utc <= datetime.now(timezone.utc):
        raise XunjiError(f"局域网证书已过期。将 {path} 改名留存后，重新启动配对。")
    return path, cert.fingerprint(hashes.SHA256()).hex()


class Pairing:
    def __init__(self, enabled):
        self.code = secrets.token_urlsafe(32) if enabled else None
        self.expires = monotonic() + 600
        self.used_by = None
        self.lock = Lock()

    def pair(self, db, body):
        if not isinstance(body, dict) or set(body) != {"code", "deviceToken"}:
            raise ValueError("配对请求有误。")
        code, token = body["code"], body["deviceToken"]
        if (
            not isinstance(code, str)
            or not isinstance(token, str)
            or not re.fullmatch(r"[a-f0-9]{64}", token)
        ):
            raise ValueError("配对信息有误。")
        digest = token_hash(token)
        with self.lock:
            if (
                not self.code
                or monotonic() >= self.expires
                or not compare_digest(self.code, code)
                or self.used_by not in (None, digest)
            ):
                raise PermissionError("配对码已过期或已使用。")
            with db:
                db.execute(
                    """INSERT INTO health_device VALUES(1,?,0) ON CONFLICT(slot) DO UPDATE
                           SET token_hash=excluded.token_hash,revision=0 WHERE token_hash<>excluded.token_hash""",
                    (digest,),
                )
            self.used_by = digest
        return {"paired": True}


class Receiver(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, obj):
        data = encode(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        try:
            lan_address(self.client_address[0])
            if self.path not in (
                "/v1/pair",
                "/v1/summaries",
                "/v1/workout-history",
                "/v1/food-labels",
                "/v1/reports",
                "/v1/notifications",
                "/v1/coach/chat",
                "/v1/coach/message",
                "/v1/coach/failure-action",
                "/v1/coach/plan",
                "/v1/coach/confirm",
            ):
                return self.reply(404, {"error": "未知接口。"})
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= (12_500_000 if self.path == "/v1/food-labels" else 1_000_000):
                return self.reply(413, {"error": "内容长度有误。"})
            with closing(self.server.open_database()) as db:
                if self.path != "/v1/pair":
                    auth = self.headers.get("Authorization", "")
                    digest = token_hash(auth[7:]) if re.fullmatch(r"Bearer [a-f0-9]{64}", auth) else None
                    if not digest or not db.execute("SELECT 1 FROM health_device WHERE token_hash=?", (digest,)).fetchone():
                        # On Windows, closing TLS with unread request bytes can drop the 401 response.
                        if length <= 32_768:
                            self.rfile.read(length)
                        raise PermissionError
                doc = json.loads(self.rfile.read(length))
                if self.path == "/v1/pair":
                    result = self.server.pairing.pair(db, doc)
                elif self.path == "/v1/food-labels":
                    result = food_labels.receive(db, digest, doc)
                elif self.path == "/v1/reports":
                    result = reports_page(doc, self.server.report_folder)
                elif self.path == "/v1/notifications":
                    result = self.server.push.register(db, digest, doc)
                elif self.path == "/v1/workout-history":
                    from health_sync import receive_workouts

                    result = receive_workouts(db, digest, doc)
                elif self.path.startswith("/v1/coach/"):
                    if self.path == "/v1/coach/chat":
                        result = self.server.chat.inspect(db)
                    elif self.path == "/v1/coach/message":
                        result = self.server.chat.send(db, doc)
                    elif self.path == "/v1/coach/failure-action":
                        result = self.server.chat.manage_failure(db, doc)
                    else:
                        from datetime import date
                        from training_templates import commit, prepare
                        from xunji import Client, guide_path, read_keys

                        client = (
                            self.server.template_client(db)
                            if self.server.template_client
                            else Client(read_keys(guide_path()), db)
                        )
                        if self.path.endswith("/plan"):
                            result = prepare(
                                client,
                                date.fromisoformat(doc["day"]),
                                self.server.report_folder,
                                self.server.template_now,
                            )
                        else:
                            result = commit(
                                client,
                                doc["id"],
                                doc.get("confirmed"),
                                self.server.report_folder,
                                self.server.template_now,
                            )
                        if doc.get("detailed_receipt") is not True:
                            differences = (result.get("receipt") or {}).get("differences") or []
                            if differences:
                                raise XunjiError("训记已接受写入。\n" + "\n".join(differences))
                else:
                    result = apply_batch(db, digest, doc)
            self.reply(200, result)
            if self.path == "/v1/summaries":
                self.server.check_nutrition()
        except PermissionError:
            self.reply(401, {"error": "请在电脑重新开启配对。"})
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
            self.reply(400, {"error": "无法识别本次请求。"})
        except XunjiError as exc:
            self.reply(409, {"error": str(exc)})
        except sqlite3.Error:
            self.reply(503, {"error": "本地数据库暂不可用，请稍后重试。"})
        except (FileNotFoundError, TimeoutError):
            self.reply(503, {"error": "电脑教练暂不可用。"})


class Server(ThreadingHTTPServer):
    def server_close(self):
        if hasattr(self, "push"):
            self.push.stop.set()
        super().server_close()

    def check_nutrition(self):
        if self.open_database is not open_store or not self.nutrition_lock.acquire(blocking=False):
            return

        def work():
            from nutrition_goals import pending_refresh, refresh_target
            from xunji import Client, day_now, guide_path, read_keys

            try:
                with closing(self.open_database()) as db:
                    if pending_refresh(db, day_now()):
                        refresh_target(Client(read_keys(guide_path()), db), day_now())
            except (OSError, ValueError, sqlite3.Error, XunjiError):
                pass  # 待复查标记保留，在下次同步或出报时继续。
            finally:
                self.nutrition_lock.release()

        Thread(target=work, daemon=True).start()

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(10)
        return connection, address

    def process_request_thread(self, request, address):
        try:
            with self.tls.wrap_socket(request, server_side=True) as secured:
                self.finish_request(secured, address)
        except (OSError, ssl.SSLError):
            pass
        finally:
            self.shutdown_request(request)


def create_server(host, port, cert_path, pairing, database=open_store, report_folder=REPORT_DIR):
    server = Server((lan_address(host), port), Receiver)
    try:
        server.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.tls.minimum_version = ssl.TLSVersion.TLSv1_2
        server.tls.load_cert_chain(cert_path)
        server.open_database = database
        server.nutrition_lock = Lock()
        server.report_folder = report_folder
        server.template_client = None
        server.template_now = None
        from coach_chat import CoachChat

        server.chat = CoachChat(database)
        from coach_push import PushService

        server.push = PushService(server)
        server.pairing = pairing
        with closing(database()) as db:
            schema(db)
            food_labels.schema(db)
            server.push.schema(db)
        server.chat.start()
        if database is open_store:
            server.push.start()
        server.check_nutrition()
        return server
    except BaseException:
        server.server_close()
        raise


def serve(host, port, pair):
    if not host:
        possible = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        hosts = []
        for entry in possible:
            try:
                hosts.append(lan_address(entry[4][0]))
            except ValueError:
                pass
        hosts = sorted({h for h in hosts if not h.startswith("127.")})
        if len(hosts) != 1:
            raise XunjiError("请用 --host 指定与手机同网的 WLAN IPv4。候选地址：" + "、".join(hosts))
        host = hosts[0]
    host = lan_address(host)
    try:
        cert_path, pin = identity(PRIVATE, host)
        if pair:
            import qrcode
            from qrcode.image.svg import SvgPathFillImage
    except ImportError:
        raise XunjiError("请用当前 Python 执行 python -m pip install -r requirements-health.txt。") from None
    pairing = Pairing(pair)
    with create_server(host, port, cert_path, pairing) as server:
        address = f"https://{host}:{server.server_port}"
        qr_path = PRIVATE / f"iPhone配对-{server.server_port}.svg"
        text_path = qr_path.with_suffix(".txt")
        try:
            if pair:
                packet = {"version": 1, "url": address, "pin": pin, "code": pairing.code}
                qrcode.make(encode(packet), image_factory=SvgPathFillImage).save(qr_path)
                text_path.write_text(encode(packet), encoding="utf-8")
                print(f"用 App 的「设置 → 扫码配对」扫描 {qr_path}。二维码 10 分钟有效。", flush=True)
            print(f"Apple 健康摘要接收中 {address}，按 Ctrl+C 结束。", flush=True)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if pair:
                qr_path.unlink(missing_ok=True)
                text_path.unlink(missing_ok=True)
